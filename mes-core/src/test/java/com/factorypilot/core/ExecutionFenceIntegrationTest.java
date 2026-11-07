package com.factorypilot.core;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.mock.mockito.SpyBean;
import org.springframework.jdbc.core.JdbcTemplate;

import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicReference;

import static com.factorypilot.core.Models.*;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

@SpringBootTest(properties={"spring.datasource.url=jdbc:h2:mem:execution-fence-tests;MODE=MySQL;DB_CLOSE_DELAY=-1",
    "factorypilot.enforce-execution-fence=true","factorypilot.outbox.enabled=false"})
class ExecutionFenceIntegrationTest {
    private static final String RUN="resource-fence-run";
    private static final String HASH="ab7bc181f797c928d89e2c155f531bbdae062204ca7caf943594bce60cfee1e0";
    private static final String PLAN="""
        [{"tool":"action-mcp.create_maintenance_order","title":"Repair optical assembly","description":"Approved explanatory text",
          "parameters":{"device_id":"DEV-L02-LASER","priority":"P1","title":"Inspect optics","description":"Inspect and calibrate optical assembly"}}]
        """;
    @Autowired WorkOrderService orders;
    @Autowired JdbcTemplate jdbc;
    @Autowired ObjectMapper json;
    @SpyBean OutboxService outbox;

    @BeforeEach void setup(){
        reset(outbox);
        jdbc.execute("CREATE TABLE IF NOT EXISTS runs(id VARCHAR(64) PRIMARY KEY,line_id VARCHAR(32),status VARCHAR(32),state_json TEXT,approval_json TEXT)");
        jdbc.execute("CREATE TABLE IF NOT EXISTS agent_execution_leases(run_id VARCHAR(64) PRIMARY KEY,owner VARCHAR(64),generation BIGINT,lease_until BIGINT)");
        for(String table:new String[]{"mes_outbox","mes_work_order_history","mes_idempotency","mes_work_orders","agent_execution_leases","runs"})jdbc.update("DELETE FROM "+table);
        jdbc.update("INSERT INTO agent_execution_leases VALUES(?,?,?,?)",RUN,"worker-one",1,System.currentTimeMillis()+60000);
        jdbc.update("INSERT INTO runs VALUES(?,?,?,?,?)",RUN,"LINE-02","executing","{\"device_id\":\"DEV-L02-LASER\",\"action_plan\":"+PLAN+"}",
            "{\"approved\":true,\"approver\":\"supervisor\",\"approval_id\":\"APR-one\",\"plan_hash\":\""+HASH+"\",\"plan_version\":1}");
    }
    private AgentCreateOrder request(String owner,long generation){return new AgentCreateOrder(RUN,"DEV-L02-LASER","LINE-02","Inspect optics","Inspect and calibrate optical assembly",Priority.P1,
        new ExecutionMetadata(owner,generation,"run-start-"+RUN,"APR-one",HASH));}

    @Test void planHashMatchesThePythonCanonicalGoldenValue() throws Exception {
        assertThat(ExecutionFence.planFingerprint(json.readTree(PLAN))).isEqualTo(HASH);
        String wire=json.writeValueAsString(request("worker-one",1));
        assertThat(wire).contains("\"task_id\"","\"approval_id\"","\"plan_hash\"");
        assertThat(json.readValue(wire,AgentCreateOrder.class)).isEqualTo(request("worker-one",1));
    }
    @Test void validCurrentGenerationCreatesOnceAndSuccessorReplaysSameBusinessAction(){
        WorkOrder first=orders.createAgent(request("worker-one",1),null);
        jdbc.update("UPDATE agent_execution_leases SET owner='worker-two',generation=2 WHERE run_id=?",RUN);
        assertThatThrownBy(()->orders.createAgent(request("worker-one",1),null)).isInstanceOf(BusinessException.class).hasMessageContaining("execution lease");
        WorkOrder replay=orders.createAgent(request("worker-two",2),null);
        assertThat(replay).isEqualTo(first);
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM mes_work_orders",Integer.class)).isEqualTo(1);
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM mes_outbox",Integer.class)).isEqualTo(1);
    }
    @Test void missingExpiredOrWrongGenerationCannotCreateAnything(){
        assertThatThrownBy(()->orders.createAgent(new AgentCreateOrder(RUN,"DEV-L02-LASER","LINE-02","Inspect optics","Inspect and calibrate optical assembly",Priority.P1),null)).isInstanceOf(BusinessException.class);
        assertThatThrownBy(()->orders.createAgent(request("worker-one",2),null)).isInstanceOf(BusinessException.class);
        jdbc.update("UPDATE agent_execution_leases SET lease_until=0 WHERE run_id=?",RUN);
        assertThatThrownBy(()->orders.createAgent(request("worker-one",1),null)).isInstanceOf(BusinessException.class);
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM mes_work_orders",Integer.class)).isZero();
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM mes_idempotency",Integer.class)).isZero();
    }
    @Test void changedTextApprovalAndPlanAreRejectedBeforeWriting(){
        AgentCreateOrder correct=request("worker-one",1);
        assertThatThrownBy(()->orders.createAgent(new AgentCreateOrder(RUN,correct.deviceId(),correct.lineId(),"Different work order",correct.description(),correct.priority(),correct.execution()),null)).isInstanceOf(BusinessException.class).hasMessageContaining("text");
        ExecutionMetadata wrong=new ExecutionMetadata("worker-one",1L,"task","different-approval",HASH);
        assertThatThrownBy(()->orders.createAgent(new AgentCreateOrder(RUN,correct.deviceId(),correct.lineId(),correct.title(),correct.description(),correct.priority(),wrong),null)).isInstanceOf(BusinessException.class).hasMessageContaining("approval");
        jdbc.update("UPDATE runs SET state_json=? WHERE id=?","{\"device_id\":\"DEV-L02-LASER\",\"action_plan\":"+PLAN.replace("Inspect optics","Altered plan")+"}",RUN);
        assertThatThrownBy(()->orders.createAgent(correct,null)).isInstanceOf(BusinessException.class).hasMessageContaining("changed after approval");
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM mes_work_orders",Integer.class)).isZero();
    }
    @Test void leaseTakeoverWaitsUntilTheResourceTransactionCommits() throws Exception {
        CountDownLatch attempted=new CountDownLatch(1),completed=new CountDownLatch(1);
        AtomicReference<Future<?>> successor=new AtomicReference<>();
        try(var pool=Executors.newSingleThreadExecutor()){
            doAnswer(call->{
                successor.set(pool.submit(()->{attempted.countDown();jdbc.update("UPDATE agent_execution_leases SET owner='successor',generation=2 WHERE run_id=?",RUN);completed.countDown();}));
                assertThat(attempted.await(2,TimeUnit.SECONDS)).isTrue();
                assertThat(completed.await(100,TimeUnit.MILLISECONDS)).isFalse();
                return call.callRealMethod();
            }).when(outbox).append(any(),anyString());
            orders.createAgent(request("worker-one",1),null);
            successor.get().get(3,TimeUnit.SECONDS);
            assertThat(completed.getCount()).isZero();
        }
        assertThatThrownBy(()->orders.createAgent(request("worker-one",1),null)).isInstanceOf(BusinessException.class);
    }
    @Test void failedResourceWriteRollsBackBusinessHistoryAndIdempotency(){
        doThrow(new IllegalStateException("synthetic outbox failure")).when(outbox).append(any(),anyString());
        assertThatThrownBy(()->orders.createAgent(request("worker-one",1),null)).isInstanceOf(IllegalStateException.class);
        for(String table:new String[]{"mes_work_orders","mes_work_order_history","mes_outbox","mes_idempotency"})
            assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM "+table,Integer.class)).isZero();
    }
    @Test void terminalRunsMayOnlyReplayAnExistingMatchingReceipt(){
        jdbc.update("UPDATE runs SET status='completed' WHERE id=?",RUN);
        assertThatThrownBy(()->orders.createAgent(request("worker-one",1),null)).isInstanceOf(BusinessException.class).hasMessageContaining("executing");
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM mes_work_orders",Integer.class)).isZero();
        jdbc.update("UPDATE runs SET status='executing' WHERE id=?",RUN);
        WorkOrder existing=orders.createAgent(request("worker-one",1),null);
        jdbc.update("UPDATE runs SET status='completed' WHERE id=?",RUN);
        assertThat(orders.createAgent(request("worker-one",1),null)).isEqualTo(existing);
    }
}
