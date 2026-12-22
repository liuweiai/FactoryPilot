package com.factorypilot.core;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.security.core.authority.SimpleGrantedAuthority;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.request.MockHttpServletRequestBuilder;

import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.stream.IntStream;

import static com.factorypilot.core.Models.*;
import static org.assertj.core.api.Assertions.assertThat;
import static org.springframework.security.test.web.servlet.request.SecurityMockMvcRequestPostProcessors.jwt;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

@SpringBootTest(properties = {"spring.datasource.url=jdbc:h2:mem:qa;MODE=MySQL;DB_CLOSE_DELAY=-1",
        "factorypilot.demo-inspections=true", "factorypilot.outbox.enabled=false"})
@AutoConfigureMockMvc
class DemoInspectionTest {
    @Autowired MockMvc mvc;
    @Autowired JdbcTemplate jdbc;
    @Autowired WorkOrderService orders;
    @Autowired ObjectMapper json;
    static final Actor BOSS = new Actor("supervisor", true);
    static final Actor TECH = new Actor("operator", false);
    static final String SAMPLE = """
            {"sequence":1,"yieldRate":98.75,"criticalDefect":false}
            """;

    WorkOrder create(boolean linked) {
        return orders.create(new CreateOrder("DEV-L02-LASER","LINE-02","Quality test",
                "Inspect the optical window", Priority.P1), linked ? UUID.randomUUID().toString() : null,
                BOSS, UUID.randomUUID().toString());
    }

    WorkOrder accept(WorkOrder order) {
        for (Action step : new Action[]{Action.CLAIM, Action.START, Action.SUBMIT, Action.VERIFY}) {
            order = orders.transition(order.id(), new Transition(order.version(), step, "QA fixture"),
                    step == Action.VERIFY ? BOSS : TECH, step.name());
        }
        return order;
    }

    MockHttpServletRequestBuilder request(WorkOrder order, String sample, String role) {
        return post("/api/work-orders/{id}/demo-inspections", order.id()).contentType("application/json")
                .content(sample).with(jwt().jwt(t -> t.subject("test-manager"))
                .authorities(new SimpleGrantedAuthority("ROLE_" + role)));
    }

    int count(WorkOrder order) {
        return jdbc.queryForObject("""
                SELECT COUNT(*) FROM mes_outbox WHERE aggregate_id=? AND event_type='QUALITY_BATCH_INSPECTED'
                """, Integer.class, order.id());
    }

    @Test void onlySupervisorCanSubmitAfterAcceptanceOfLinkedRepair() throws Exception {
        var open = create(true);
        mvc.perform(request(open, SAMPLE, "SUPERVISOR")).andExpect(status().isConflict());
        var accepted = accept(open);
        mvc.perform(request(accepted, SAMPLE, "OPERATOR")).andExpect(status().isForbidden());
        var manual = accept(create(false));
        mvc.perform(request(manual, SAMPLE, "ADMIN")).andExpect(status().isConflict());
        assertThat(count(open)).isZero();
        assertThat(count(manual)).isZero();
    }

    @Test void nextBatchUsesAuthoritativeIdentityAndRejectsEditsAndGaps() throws Exception {
        var order = accept(create(true));
        mvc.perform(request(order, SAMPLE, "SUPERVISOR")).andExpect(status().isOk())
                .andExpect(jsonPath("$.sequence").value(1)).andExpect(jsonPath("$.duplicate").value(false))
                .andExpect(jsonPath("$.batchId").value("SIM-001"));
        mvc.perform(request(order, SAMPLE, "SUPERVISOR")).andExpect(status().isOk())
                .andExpect(jsonPath("$.duplicate").value(true));
        mvc.perform(request(order, SAMPLE.replace("98.75","94.2"), "SUPERVISOR")).andExpect(status().isConflict());
        mvc.perform(request(order, SAMPLE.replace(":1,",":3,"), "SUPERVISOR")).andExpect(status().isConflict());
        assertThat(count(order)).isOne();
        String raw = jdbc.queryForObject("""
                SELECT payload FROM mes_outbox WHERE aggregate_id=? AND aggregate_version=?
                AND event_type='QUALITY_BATCH_INSPECTED' AND status='PENDING'
                """, String.class, order.id(), order.version() + 1);
        var payload = json.readTree(raw);
        assertThat(payload.path("reportedBy").asText()).isEqualTo("test-manager");
        assertThat(payload.path("runId").asText()).isEqualTo(order.runId());
        assertThat(payload.path("lineId").asText()).isEqualTo("LINE-02");
        assertThat(payload.path("deviceId").asText()).isEqualTo("DEV-L02-LASER");
        assertThat(payload.path("yieldRate").asDouble()).isEqualTo(98.75);
        assertThat(orders.get(order.id())).isEqualTo(order);
    }

    @Test void noMissingFieldsOrArbitraryEventsOrInvalidValues() throws Exception {
        var order = accept(create(true));
        for (String invalid : new String[]{
                SAMPLE.replace("98.75", "100.1"), SAMPLE.replace("98.75", "-1"),
                SAMPLE.replace("98.75", "98.758"), SAMPLE.replace(":1,",":0,"),
                SAMPLE.replace(":1,",":1.5,"), SAMPLE.replace("false","null"),
                SAMPLE.replace("false","\"false\""), SAMPLE.replace("false","false,\"runId\":\"other\"")}) {
            mvc.perform(request(order, invalid, "ADMIN")).andExpect(status().isBadRequest());
        }
        assertThat(count(order)).isZero();
    }

    @Test void simultaneousSubmissionsCommitOneObservation() throws Exception {
        var order = accept(create(true));
        var start = new CountDownLatch(1);
        try (var pool = Executors.newFixedThreadPool(6)) {
            var attempts = IntStream.range(0,6).mapToObj(i -> pool.submit(() -> {
                start.await();
                var response = mvc.perform(request(order, SAMPLE, "SUPERVISOR"))
                        .andExpect(status().isOk()).andReturn().getResponse();
                return json.readTree(response.getContentAsString()).get("duplicate").booleanValue();
            })).toList();
            start.countDown();
            int firstWrites = 0;
            for (Future<Boolean> result : attempts) if (!result.get()) firstWrites++;
            assertThat(firstWrites).isOne();
        }
        assertThat(count(order)).isOne();
    }
}
