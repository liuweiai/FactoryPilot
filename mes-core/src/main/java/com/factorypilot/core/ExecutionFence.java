package com.factorypilot.core;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;
import org.springframework.transaction.support.TransactionSynchronizationManager;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.*;

import static com.factorypilot.core.Models.*;

/** Shared-MySQL resource fence. The lease lock is retained until the business write commits. */
@Component
public class ExecutionFence {
    private static final ObjectMapper CANONICAL_JSON = new ObjectMapper();
    private final JdbcTemplate jdbc;
    private final ObjectMapper json;
    private final boolean enforced;

    public ExecutionFence(JdbcTemplate jdbc,ObjectMapper json,
            @Value("${factorypilot.enforce-execution-fence:false}") boolean enforced) {
        this.jdbc=jdbc;this.json=json;this.enforced=enforced;
    }
    public boolean enforced(){return enforced;}

    public Authorization authorize(AgentCreateOrder order) {
        if(!TransactionSynchronizationManager.isActualTransactionActive())
            throw new IllegalStateException("Execution fencing requires the business transaction");
        ExecutionMetadata execution=order.execution();
        if(execution==null||execution.owner()==null||execution.generation()==null)
            throw leaseLost();
        var leases=jdbc.query("SELECT owner,generation,lease_until FROM agent_execution_leases WHERE run_id=? FOR UPDATE",
            (row,index)->new Lease(row.getString("owner"),row.getLong("generation"),row.getLong("lease_until")),order.runId());
        if(leases.size()!=1)throw leaseLost();
        Lease lease=leases.getFirst();
        if(!execution.owner().equals(lease.owner)||execution.generation()!=lease.generation||lease.expiresAt<=System.currentTimeMillis())
            throw leaseLost();
        var runs=jdbc.query("SELECT line_id,status,state_json,approval_json FROM runs WHERE id=? FOR UPDATE",
            (row,index)->new Run(row.getString("line_id"),row.getString("status"),row.getString("state_json"),row.getString("approval_json")),order.runId());
        if(runs.size()!=1)throw BusinessException.forbidden("No durable run authorizes this work order");
        try {
            Run run=runs.getFirst();
            JsonNode state=json.readTree(run.state),approval=json.readTree(run.approval);
            String actor=verifyApprovedAction(run.line,state,approval,order,true);
            if(!Set.of("executing","completed","failed").contains(run.status))
                throw BusinessException.forbidden("Run phase does not authorize work-order execution");
            return new Authorization(actor,run.status);
        } catch(JsonProcessingException|IllegalArgumentException error) {
            throw BusinessException.forbidden("Durable action authorization is invalid");
        }
    }

    static String verifyApprovedAction(String line,JsonNode state,JsonNode approval,AgentCreateOrder order,boolean requireCredential) {
        if(state==null||approval==null||!approval.path("approved").isBoolean()||!approval.path("approved").booleanValue()
            ||approval.path("approval_id").asText().isBlank()||approval.path("approver").asText().isBlank()
            ||!order.lineId().equals(line)||!order.deviceId().equals(state.path("device_id").asText()))
            throw BusinessException.forbidden("No matching durable approval for this run, device and line");
        ExecutionMetadata execution=order.execution();
        if((requireCredential&&execution==null)||(execution!=null&&!approval.path("approval_id").asText().equals(execution.approvalId())))
            throw BusinessException.forbidden("Execution credential does not match the current approval");
        JsonNode plan=state.path("action_plan");
        if(!plan.isArray())throw BusinessException.forbidden("The approved run has no executable plan");
        String approvedHash=approval.path("plan_hash").asText("");
        if(!approvedHash.isEmpty()) {
            if(!approvedHash.equals(planFingerprint(plan)))throw BusinessException.forbidden("The action plan changed after approval");
            if(execution!=null&&!approvedHash.equals(execution.planHash()))
                throw BusinessException.forbidden("Execution credential does not match the approved plan");
        }
        List<JsonNode> matches=new ArrayList<>();
        for(JsonNode action:plan)if("action-mcp.create_maintenance_order".equals(action.path("tool").asText()))matches.add(action);
        if(matches.size()!=1)throw BusinessException.forbidden("The work-order action is absent or ambiguous");
        JsonNode action=matches.getFirst(),parameters=action.path("parameters");
        if(!parameters.isObject()||!order.deviceId().equals(parameters.path("device_id").asText())
            ||!order.priority().name().equals(parameters.path("priority").asText()))
            throw BusinessException.forbidden("Work-order parameters do not match the approved action plan");
        Set<String> allowed=Set.of("device_id","priority","title","description");
        parameters.fieldNames().forEachRemaining(key->{if(!allowed.contains(key))throw BusinessException.forbidden("Unsupported approved work-order parameter");});
        String title=parameters.has("title")?parameters.path("title").asText():action.path("title").asText();
        String description=parameters.has("description")?parameters.path("description").asText():action.path("description").asText();
        // Old approvals did not bind explanatory text. New hashed plans bind all
        // executable fields; do not reinterpret old text as new approval scope.
        if((!approvedHash.isEmpty()||parameters.has("title"))&&!order.title().equals(title)
            ||(!approvedHash.isEmpty()||parameters.has("description"))&&!order.description().equals(description))
            throw BusinessException.forbidden("Work-order text does not match the approved action plan");
        String actor=approval.path("approver").asText();
        if(actor.length()>100)throw BusinessException.forbidden("Approval actor exceeds policy");
        return actor;
    }

    static String planFingerprint(JsonNode plan) {
        try {
            byte[] bytes=CANONICAL_JSON.writeValueAsString(sortedValue(plan)).getBytes(StandardCharsets.UTF_8);
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
        } catch(Exception error) {throw new IllegalArgumentException("Invalid approved action plan",error);}
    }
    private static Object sortedValue(JsonNode value) {
        if(value.isObject()){Map<String,Object> result=new TreeMap<>();value.fields().forEachRemaining(entry->result.put(entry.getKey(),sortedValue(entry.getValue())));return result;}
        if(value.isArray()){List<Object> result=new ArrayList<>();value.forEach(item->result.add(sortedValue(item)));return result;}
        if(value.isNull())return null;
        if(value.isTextual())return value.textValue();
        if(value.isBoolean())return value.booleanValue();
        if(value.isIntegralNumber())return value.bigIntegerValue();
        if(value.isFloatingPointNumber())return value.decimalValue();
        throw new IllegalArgumentException("Unsupported action plan value");
    }
    private static BusinessException leaseLost(){return new BusinessException(HttpStatus.CONFLICT,"EXECUTION_LEASE_LOST","Worker no longer owns the current execution lease");}
    private record Lease(String owner,long generation,long expiresAt){}
    private record Run(String line,String status,String state,String approval){}
    public record Authorization(String actor,String status){}
}
