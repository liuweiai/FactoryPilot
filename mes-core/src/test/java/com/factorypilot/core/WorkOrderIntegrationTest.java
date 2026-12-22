package com.factorypilot.core;

import org.junit.jupiter.api.*;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.boot.test.mock.mockito.SpyBean;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.security.core.authority.SimpleGrantedAuthority;
import org.springframework.test.web.servlet.MockMvc;
import java.util.*;
import java.time.Duration;
import java.util.concurrent.atomic.AtomicInteger;
import com.fasterxml.jackson.databind.ObjectMapper;
import io.micrometer.core.instrument.MeterRegistry;
import java.util.concurrent.*;
import static com.factorypilot.core.Models.*;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;
import static org.springframework.security.test.web.servlet.request.SecurityMockMvcRequestPostProcessors.jwt;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

@SpringBootTest(properties={"spring.datasource.url=jdbc:h2:mem:core-tests;MODE=MySQL;DB_CLOSE_DELAY=-1","factorypilot.outbox.enabled=false","factorypilot.outbox.max-attempts=2"})
@AutoConfigureMockMvc
class WorkOrderIntegrationTest {
    @Autowired WorkOrderService orders;
    @Autowired JdbcTemplate jdbc;
    @Autowired MockMvc mvc;
    @Autowired MeterRegistry metrics;
    @Autowired ObjectMapper json;
    @SpyBean OutboxService outbox;
    @MockBean AgentClient agent;
    static final Actor BOSS=new Actor("supervisor",true);
    static final Actor TECH=new Actor("technician",false);
    static final CreateOrder REQUEST=new CreateOrder("DEV-L02-LASER","LINE-02","Laser inspection","Inspect optics and record maintenance result",Priority.P1);
    @BeforeEach void clean() {
        waitForIdle();
        reset(agent);reset(outbox);
        jdbc.update("DELETE FROM mes_outbox");jdbc.update("DELETE FROM mes_work_order_history");jdbc.update("DELETE FROM mes_idempotency");jdbc.update("DELETE FROM mes_work_orders");
    }
    @Test void completeLifecycleRejectsStaleAndUnauthorizedActions() {
        WorkOrder order=orders.create(REQUEST,null,BOSS,"create");
        assertThat(order.version()).isZero();
        order=orders.transition(order.id(),new Transition(0L,Action.CLAIM,"take responsibility"),TECH,"claim");
        String id=order.id();
        assertThatThrownBy(()->orders.transition(id,new Transition(0L,Action.START,"stale request"),TECH,"stale")).isInstanceOf(BusinessException.class).hasMessageContaining("changed");
        assertThatThrownBy(()->orders.transition(id,new Transition(1L,Action.START,"wrong assignee"),new Actor("someone-else",false),"wrong")).isInstanceOf(BusinessException.class).hasMessageContaining("assigned");
        order=orders.transition(id,new Transition(1L,Action.START,"started repairs"),TECH,"start");
        order=orders.transition(id,new Transition(2L,Action.SUBMIT,"optics cleaned and calibration recorded"),TECH,"submit");
        assertThatThrownBy(()->orders.transition(id,new Transition(3L,Action.VERIFY,"self approve"),TECH,"self")).isInstanceOf(BusinessException.class).hasMessageContaining("Supervisor");
        order=orders.transition(id,new Transition(3L,Action.REJECT,"Need calibration evidence"),BOSS,"reject");
        order=orders.transition(id,new Transition(4L,Action.SUBMIT,"evidence added"),TECH,"resubmit");
        order=orders.transition(id,new Transition(5L,Action.VERIFY,"evidence verified"),BOSS,"verify");
        assertThat(order.status()).isEqualTo(Status.CLOSED);
        assertThat(orders.history(id, 0, 100).items()).hasSize(7);
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM mes_outbox",Integer.class)).isEqualTo(7);
    }
    @Test void standardProfileDoesNotAcceptSyntheticBatches() throws Exception {
        mvc.perform(post("/api/work-orders/WO-123/demo-inspections")
                .with(jwt().authorities(new SimpleGrantedAuthority("ROLE_SUPERVISOR")))
                .contentType("application/json").content(DemoInspectionTest.SAMPLE))
                .andExpect(status().isNotFound());
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM mes_outbox",Integer.class)).isZero();
    }
    @Test void replayReturnsOriginalSnapshotAndRejectsPayloadMismatch() {
        WorkOrder created=orders.create(REQUEST,null,BOSS,"same");
        orders.transition(created.id(),new Transition(0L,Action.CLAIM,"claim"),TECH,"claim");
        WorkOrder replay=orders.create(REQUEST,null,BOSS,"same");
        assertThat(replay).isEqualTo(created);
        assertThatThrownBy(()->orders.create(new CreateOrder(REQUEST.deviceId(),REQUEST.lineId(),"Different title",REQUEST.description(),Priority.P2),null,BOSS,"same"))
            .isInstanceOf(BusinessException.class).hasMessageContaining("different request");
    }
    @Test void simultaneousDuplicateCreateCommitsExactlyOneBusinessRecord() throws Exception {
        var results=concurrent(8,i->orders.create(REQUEST,null,BOSS,"parallel-create").id());
        assertThat(new HashSet<>(results)).hasSize(1);
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM mes_work_orders",Integer.class)).isEqualTo(1);
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM mes_outbox",Integer.class)).isEqualTo(1);
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM mes_work_order_history",Integer.class)).isEqualTo(1);
    }
    @Test void concurrentTechniciansCannotBothClaim() throws Exception {
        String id=orders.create(REQUEST,null,BOSS,"create").id();
        var results=concurrent(8,i->{
            try {orders.transition(id,new Transition(0L,Action.CLAIM,"concurrent claim"),new Actor("tech-"+i,false),"claim-"+i);return true;}
            catch(BusinessException e) {return false;}
        });
        assertThat(results.stream().filter(Boolean::booleanValue).count()).isEqualTo(1);
        assertThat(orders.get(id).version()).isEqualTo(1);
        assertThat(orders.history(id, 0, 100).items()).hasSize(2);
    }
    @Test void outboxFailureRollsBackOrderHistoryAndIdempotencyTogether() {
        doThrow(new IllegalStateException("synthetic append failure")).when(outbox).append(any(),anyString());
        assertThatThrownBy(()->orders.create(REQUEST,null,BOSS,"rollback")).isInstanceOf(IllegalStateException.class);
        for(String table:List.of("mes_work_orders","mes_work_order_history","mes_outbox","mes_idempotency")) {
            assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM "+table,Integer.class)).isZero();
        }
    }
    @Test void outboxFailureRetriesThenDeadLetterCanBeReplayed() {
        orders.create(REQUEST,null,BOSS,"event");
        doThrow(new IllegalStateException("remote down")).when(agent).deliver(any());
        dispatch();
        var event=outbox.list(0,20).items().getFirst();
        assertThat(event.status()).isEqualTo("RETRY");assertThat(event.attempts()).isEqualTo(1);
        jdbc.update("UPDATE mes_outbox SET available_at=0");
        dispatch();
        assertThat(outbox.list(0,20).items().getFirst().status()).isEqualTo("DEAD");
        outbox.retry(event.id());
        doNothing().when(agent).deliver(any());dispatch();
        assertThat(outbox.list(0,20).items().getFirst().status()).isEqualTo("DELIVERED");
        verify(agent,times(3)).deliver(any());
    }
    @Test void expiredLeaseIsRecoveredButOldOwnerCannotAcknowledge() {
        orders.create(REQUEST,null,BOSS,"lease");
        doAnswer(invocation->{jdbc.update("UPDATE mes_outbox SET lease_owner='new-worker',lease_until=0");return null;}).when(agent).deliver(any());
        dispatch();
        assertThat(outbox.list(0,20).items().getFirst().status()).isEqualTo("IN_FLIGHT");
        doNothing().when(agent).deliver(any());dispatch();
        assertThat(outbox.list(0,20).items().getFirst().status()).isEqualTo("DELIVERED");
    }
    @Test void finalAttemptCrashBecomesDeadAfterLeaseExpires() {
        orders.create(REQUEST,null,BOSS,"crash");
        jdbc.update("UPDATE mes_outbox SET status='IN_FLIGHT',attempts=2,lease_until=0,lease_owner='dead-worker'");
        dispatch();assertThat(outbox.list(0,20).items().getFirst().status()).isEqualTo("DEAD");
        verifyNoInteractions(agent);
    }
    @Test void outboxPreservesAggregateVersionOrderAcrossRetries() {
        WorkOrder created=orders.create(REQUEST,null,BOSS,"ordered");
        orders.transition(created.id(),new Transition(0L,Action.CLAIM,"claim"),TECH,"ordered-claim");
        doThrow(new IllegalStateException("temporary failure")).when(agent).deliver(any());
        dispatch();dispatch();
        verify(agent,times(1)).deliver(any());
        doNothing().when(agent).deliver(any());jdbc.update("UPDATE mes_outbox SET available_at=0");
        dispatch();dispatch();
        var events=org.mockito.ArgumentCaptor.forClass(OutboxEvent.class);
        verify(agent,times(3)).deliver(events.capture());
        assertThat(events.getAllValues().stream().map(OutboxEvent::eventType).toList())
            .containsExactly("WORK_ORDER_CREATED","WORK_ORDER_CREATED","WORK_ORDER_CLAIM");
    }
    @Test void httpPermissionsAndInputValidationAreEnforced() throws Exception {
        mvc.perform(get("/api/work-orders")).andExpect(status().isUnauthorized());
        mvc.perform(get("/actuator/metrics")).andExpect(status().isUnauthorized());
        mvc.perform(get("/internal/work-orders").param("runId","abc")).andExpect(status().isUnauthorized());
        mvc.perform(get("/api/outbox").with(jwt().authorities(new SimpleGrantedAuthority("ROLE_OPERATOR")))).andExpect(status().isForbidden());
        String body="{\"deviceId\":\"DEV-L02-LASER\",\"lineId\":\"LINE-02\",\"title\":\"Inspect optics\",\"description\":\"Check and calibrate optical assembly\",\"priority\":\"P1\"}";
        mvc.perform(post("/api/work-orders").with(jwt().authorities(new SimpleGrantedAuthority("ROLE_OPERATOR"))).contentType("application/json").header("Idempotency-Key","create").content(body)).andExpect(status().isForbidden());
        mvc.perform(post("/api/work-orders").with(jwt().authorities(new SimpleGrantedAuthority("ROLE_SUPERVISOR"))).contentType("application/json").content(body)).andExpect(status().isBadRequest());
        mvc.perform(get("/api/work-orders").with(jwt()).param("size","10000")).andExpect(status().isBadRequest());
        String id=orders.create(REQUEST,null,BOSS,"existing").id();
        mvc.perform(post("/api/work-orders/"+id+"/transitions").with(jwt()).contentType("application/json").header("Idempotency-Key","missing-version").content("{\"action\":\"CLAIM\",\"comment\":\"claim\"}")).andExpect(status().isBadRequest());
    }
    private void dispatch() {
        outbox.dispatchOnce();
        waitForIdle();
    }

    private void waitForIdle() {
        try {
            assertThat(outbox.awaitIdle(Duration.ofSeconds(8))).isTrue();
        } catch (InterruptedException exception) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException(exception);
        }
    }

    @Test void cursorTraversesEqualTimestampsWithoutDuplicatesAndExcludesNewerInsertions() {
        List<String> ids = new ArrayList<>();
        for (int index = 0; index < 7; index++) {
            ids.add(orders.create(REQUEST, null, BOSS, "cursor-" + index).id());
        }
        jdbc.update("UPDATE mes_work_orders SET created_at=1000");
        ids.sort(Comparator.reverseOrder());
        CursorPage<WorkOrderSummary> first = orders.cursor(3, Status.CREATED, null);
        assertThat(first.items().stream().map(WorkOrderSummary::id).toList()).containsExactlyElementsOf(ids.subList(0, 3));
        WorkOrder newer = orders.create(REQUEST, null, BOSS, "cursor-new");
        assertThat(newer).isNotNull();
        CursorPage<WorkOrderSummary> second = orders.cursor(3, Status.CREATED, first.nextCursor());
        CursorPage<WorkOrderSummary> third = orders.cursor(3, Status.CREATED, second.nextCursor());
        List<String> traversed = new ArrayList<>();
        for (var page : List.of(first, second, third)) {
            traversed.addAll(page.items().stream().map(WorkOrderSummary::id).toList());
        }
        assertThat(traversed).containsExactlyElementsOf(ids);
        assertThat(third.hasMore()).isFalse();
        assertThat(third.nextCursor()).isNull();
        assertThatThrownBy(() -> orders.cursor(3, Status.ASSIGNED, first.nextCursor()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("cursor");
        assertThatThrownBy(() -> orders.cursor(3, null, "!malformed!"))
                .isInstanceOf(BusinessException.class);
    }

    @Test void listOmitsDescriptionAndHistoryHasBoundedPageContract() throws Exception {
        WorkOrder order = orders.create(REQUEST, null, BOSS, "summary");
        orders.transition(order.id(), new Transition(0L, Action.CLAIM, "claim"), TECH, "summary-claim");
        mvc.perform(get("/api/work-orders").with(jwt())).andExpect(status().isOk())
                .andExpect(jsonPath("$.items[0].description").doesNotExist())
                .andExpect(jsonPath("$.total").value(1));
        mvc.perform(get("/api/work-orders/" + order.id()).with(jwt())).andExpect(status().isOk())
                .andExpect(jsonPath("$.description").value(REQUEST.description()));
        mvc.perform(get("/api/work-orders/" + order.id() + "/history").with(jwt())
                .param("page", "1").param("size", "1")).andExpect(status().isOk())
                .andExpect(jsonPath("$.total").value(2)).andExpect(jsonPath("$.items.length()").value(1))
                .andExpect(jsonPath("$.items[0].action").value("CLAIM"));
        mvc.perform(get("/api/work-orders").with(jwt()).param("page", "10001").param("size", "1"))
                .andExpect(status().isBadRequest());
        mvc.perform(get("/api/work-orders/" + order.id() + "/history").with(jwt()).param("size", "101"))
                .andExpect(status().isBadRequest());
    }

    @Test void opaqueKeysRemainCaseSensitiveAndPageCopiesItsInput() {
        WorkOrder upper = orders.create(REQUEST, null, BOSS, "Create-A");
        WorkOrder lower = orders.create(REQUEST, null, BOSS, "create-a");
        assertThat(upper.id()).isNotEqualTo(lower.id());
        assertThat(orders.create(REQUEST, null, BOSS, "Create-A")).isEqualTo(upper);
        var input = new ArrayList<>(List.of("first"));
        Page<String> page = new Page<>(input, 1, 0, 20);
        input.add("later");
        assertThat(page.items()).containsExactly("first");
        assertThatThrownBy(() -> page.items().add("forbidden")).isInstanceOf(UnsupportedOperationException.class);
        assertThatThrownBy(() -> orders.create(
                new CreateOrder("bad", "LINE-02", REQUEST.title(), REQUEST.description(), Priority.P1),
                null, BOSS, "invalid-device")).isInstanceOf(BusinessException.class);
    }

    @Test void outboxBoundsConcurrencyAndDoesNotClaimOverflowWhileWorkersAreBlocked() throws Exception {
        for (int index = 0; index < 7; index++) {
            orders.create(REQUEST, null, BOSS, "parallel-outbox-" + index);
        }
        CountDownLatch entered = new CountDownLatch(4);
        CountDownLatch release = new CountDownLatch(1);
        AtomicInteger active = new AtomicInteger();
        AtomicInteger maximum = new AtomicInteger();
        doAnswer(invocation -> {
            int running = active.incrementAndGet();
            maximum.accumulateAndGet(running, Math::max);
            entered.countDown();
            try {
                assertThat(release.await(8, TimeUnit.SECONDS)).isTrue();
            } finally {
                active.decrementAndGet();
            }
            return null;
        }).when(agent).deliver(any());
        try {
            outbox.dispatchOnce();
            assertThat(entered.await(5, TimeUnit.SECONDS)).isTrue();
            assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM mes_outbox WHERE status='IN_FLIGHT'", Integer.class)).isEqualTo(4);
            assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM mes_outbox WHERE attempts=0 AND status='PENDING'", Integer.class)).isEqualTo(3);
            outbox.dispatchOnce();
            assertThat(maximum.get()).isEqualTo(4);
            assertThat(metrics.get("mes.outbox.rejected").tag("reason", "capacity").counter().count()).isGreaterThan(0);
        } finally {
            release.countDown();
            waitForIdle();
        }
        doNothing().when(agent).deliver(any());
        dispatch();
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM mes_outbox WHERE status='DELIVERED'", Integer.class)).isEqualTo(7);
    }

    @Test void gracefulWorkerShutdownFinishesInFlightAndFreshDispatcherResumesUnclaimedWork() throws Exception {
        orders.create(REQUEST, null, BOSS, "shutdown-first");
        orders.create(REQUEST, null, BOSS, "shutdown-second");
        CountDownLatch entered = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        doAnswer(invocation -> {
            entered.countDown();
            assertThat(release.await(5, TimeUnit.SECONDS)).isTrue();
            return null;
        }).when(agent).deliver(any());
        OutboxService dispatcher = new OutboxService(jdbc, json, agent,
                new io.micrometer.core.instrument.simple.SimpleMeterRegistry(),
                new PaginationPolicy(10000), false, 2, 30, 1, 20, 2);
        try (var shutdownPool = Executors.newSingleThreadExecutor()) {
            dispatcher.dispatchOnce();
            assertThat(entered.await(5, TimeUnit.SECONDS)).isTrue();
            Future<?> shutdown = shutdownPool.submit(dispatcher::close);
            release.countDown();
            shutdown.get(5, TimeUnit.SECONDS);
            assertThat(dispatcher.awaitIdle(Duration.ofSeconds(1))).isTrue();
            dispatcher.dispatchOnce();
            assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM mes_outbox WHERE status='DELIVERED'", Integer.class)).isEqualTo(1);
            assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM mes_outbox WHERE status='PENDING' AND attempts=0", Integer.class)).isEqualTo(1);
        } finally {
            release.countDown();
            dispatcher.close();
        }
        doNothing().when(agent).deliver(any());
        var registry = new io.micrometer.core.instrument.simple.SimpleMeterRegistry();
        try {
            OutboxService restarted = new OutboxService(jdbc, json, agent, registry,
                    new PaginationPolicy(10000), false, 2, 30, 1, 20, 2);
            try {
                restarted.dispatchOnce();
                assertThat(restarted.awaitIdle(Duration.ofSeconds(3))).isTrue();
                assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM mes_outbox WHERE status='DELIVERED'", Integer.class)).isEqualTo(2);
            } finally {
                restarted.close();
            }
        } finally {
            registry.close();
        }
    }

    private static <T> List<T> concurrent(int count,java.util.function.IntFunction<T> task) throws Exception {
        try(var pool=Executors.newFixedThreadPool(count)) {
            var gate=new CountDownLatch(1);List<Future<T>> futures=new ArrayList<>();
            for(int i=0;i<count;i++){int index=i;futures.add(pool.submit(()->{gate.await();return task.apply(index);}));}
            gate.countDown();List<T> result=new ArrayList<>();for(var f:futures)result.add(f.get(15,TimeUnit.SECONDS));return result;
        }
    }
}
