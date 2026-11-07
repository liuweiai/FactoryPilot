package com.factorypilot.core;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import io.micrometer.core.instrument.MeterRegistry;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionTemplate;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.time.Instant;
import java.util.*;
import java.util.function.Supplier;
import java.util.regex.Pattern;
import static com.factorypilot.core.Models.*;

@Service
public class WorkOrderService {
    private final JdbcTemplate jdbc;
    private final TransactionTemplate tx;
    private final ObjectMapper json;
    private final OutboxService outbox;
    private final MeterRegistry metrics;
    private final PaginationPolicy pagination;
    private final WorkOrderCursor cursors;
    private final ExecutionFence executionFence;
    private static final Pattern DEVICE = Pattern.compile("DEV-L(\\d{2})-LASER");
    private static final Pattern LINE = Pattern.compile("LINE-(\\d{2})");
    private static final String SUMMARY_COLUMNS = "id,run_id,device_id,line_id,title,priority,status,assignee,version,created_by,created_at,updated_at";
    private static final RowMapper<WorkOrder> ORDER=(rs,n)->mapOrder(rs);
    private static final RowMapper<WorkOrderSummary> SUMMARY = (rs, row) -> mapSummary(rs);

    public WorkOrderService(JdbcTemplate jdbc, TransactionTemplate tx, ObjectMapper json,
            OutboxService outbox, MeterRegistry metrics, PaginationPolicy pagination, WorkOrderCursor cursors, ExecutionFence executionFence) {
        this.jdbc = jdbc;
        this.tx = tx;
        this.json = json;
        this.outbox = outbox;
        this.metrics = metrics;
        this.pagination = pagination;
        this.cursors = cursors;
        this.executionFence = executionFence;
    }
    public boolean enforcesAgentFence(){return executionFence.enforced();}
    public WorkOrder createAgent(AgentCreateOrder request,String verifiedActor) {
        String key="agent:"+request.runId()+":"+request.deviceId();
        if(!executionFence.enforced())return create(request.order(),request.runId(),new Actor(verifiedActor,true),key);
        return tx.execute(ignored->{
            ExecutionFence.Authorization authorization=executionFence.authorize(request);
            String actor=authorization.actor();
            // The lease row serializes Agent calls for the same run. A replay
            // must be found before attempting the nested REQUIRED transaction:
            // catching its duplicate INSERT would otherwise mark this outer
            // transaction rollback-only even after returning the cached result.
            var receipt=existingReplay("create:"+actor,key,List.of(request.order(),request.runId()));
            if(receipt.isPresent())return receipt.get();
            if(!authorization.status().equals("executing"))
                throw BusinessException.forbidden("Only an executing approved run may create a new work order");
            // create() joins this transaction. Execution metadata is deliberately
            // absent from the business idempotency fingerprint.
            return create(request.order(),request.runId(),new Actor(actor,true),key);
        });
    }
    private Optional<WorkOrder> existingReplay(String scope,String key,Object payload) {
        var receipts=jdbc.queryForList("SELECT fingerprint,response_json FROM mes_idempotency WHERE scope=? AND request_key=?",scope,key);
        if(receipts.isEmpty())return Optional.empty();
        if(!sha(json(payload)).equals(receipts.getFirst().get("fingerprint")))
            throw BusinessException.conflict("Idempotency-Key was already used for a different request");
        try{return Optional.of(json.readValue((String)receipts.getFirst().get("response_json"),WorkOrder.class));}
        catch(JsonProcessingException error){throw new IllegalStateException("Persisted idempotency response cannot be decoded",error);}
    }
    public WorkOrder create(CreateOrder request,String runId,Actor actor,String key) {
        if(!actor.supervisor()) throw BusinessException.forbidden("Only supervisors may create work orders");
        validateDeviceLine(request);
        return idempotent("create:"+actor.name(),key,List.of(request,runId==null?"":runId),()->{
            long now=System.currentTimeMillis();String id="WO-"+UUID.randomUUID();
            jdbc.update("INSERT INTO mes_work_orders(id,run_id,device_id,line_id,title,description,priority,status,assignee,version,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,'CREATED',NULL,0,?,?,?)",
                id,runId,request.deviceId(),request.lineId(),request.title(),request.description(),request.priority().name(),actor.name(),now,now);
            WorkOrder order=get(id);
            history(order,"CREATE",null,actor.name(),runId==null?"Manual work order":"Approved Agent recommendation");
            outbox.append(order,"WORK_ORDER_CREATED");
            return order;
        });
    }
    public WorkOrder transition(String id,Transition request,Actor actor,String key) {
        return idempotent("transition:"+actor.name()+":"+id,key,request,()->{
            WorkOrder before=get(id);
            if(before.version()!=request.version()) throw BusinessException.conflict("Work order changed; refresh before retrying");
            Status next;
            String assignee=before.assignee();
            switch(request.action()) {
                case CLAIM -> { requireStatus(before,Status.CREATED);next=Status.ASSIGNED;assignee=actor.name(); }
                case START -> { requireAssignee(before,actor);requireStatus(before,Status.ASSIGNED);next=Status.IN_PROGRESS; }
                case SUBMIT -> { requireAssignee(before,actor);requireStatus(before,Status.IN_PROGRESS);next=Status.PENDING_VERIFICATION; }
                case VERIFY -> { requireSupervisor(actor);requireStatus(before,Status.PENDING_VERIFICATION);next=Status.CLOSED; }
                case REJECT -> { requireSupervisor(actor);requireStatus(before,Status.PENDING_VERIFICATION);next=Status.IN_PROGRESS; }
                case CANCEL -> { requireSupervisor(actor);if(before.status()!=Status.CREATED && before.status()!=Status.ASSIGNED) throw BusinessException.conflict("Only unstarted orders can be cancelled");next=Status.CANCELLED; }
                default -> throw BusinessException.conflict("Unsupported transition");
            }
            int changed=jdbc.update("UPDATE mes_work_orders SET status=?,assignee=?,version=version+1,updated_at=? WHERE id=? AND version=? AND status=?",
                next.name(),assignee,System.currentTimeMillis(),id,request.version(),before.status().name());
            if(changed!=1) throw BusinessException.conflict("Concurrent update detected; refresh work order");
            WorkOrder order=get(id);
            history(order,request.action().name(),before.status().name(),actor.name(),request.comment());
            outbox.append(order,"WORK_ORDER_"+request.action().name());
            return order;
        });
    }
    public WorkOrder get(String id) {
        List<WorkOrder> rows=jdbc.query("SELECT * FROM mes_work_orders WHERE id=?",ORDER,id);
        if(rows.isEmpty()) throw new BusinessException(HttpStatus.NOT_FOUND,"NOT_FOUND","Work order does not exist");
        return rows.getFirst();
    }
    public List<WorkOrder> byRun(String runId) { return jdbc.query("SELECT * FROM mes_work_orders WHERE run_id=? ORDER BY created_at,id",ORDER,runId); }
    public Page<WorkOrderSummary> list(int page, int size, Status status) {
        long offset = pagination.offset(page, size);
        String where = status == null ? "" : " WHERE status=?";
        List<Object> parameters = new ArrayList<>();
        if (status != null) {
            parameters.add(status.name());
        }
        Long count = jdbc.queryForObject("SELECT COUNT(*) FROM mes_work_orders" + where, Long.class, parameters.toArray());
        parameters.add(size);
        parameters.add(offset);
        List<WorkOrderSummary> rows = jdbc.query("SELECT " + SUMMARY_COLUMNS + " FROM mes_work_orders"
                + where + " ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?", SUMMARY, parameters.toArray());
        return new Page<>(rows, count == null ? 0 : count, page, size);
    }

    public CursorPage<WorkOrderSummary> cursor(int size, Status status, String token) {
        pagination.validateSize(size);
        WorkOrderCursor.Position position = cursors.decode(token, status);
        List<String> predicates = new ArrayList<>();
        List<Object> parameters = new ArrayList<>();
        if (status != null) {
            predicates.add("status=?");
            parameters.add(status.name());
        }
        if (position != null) {
            predicates.add("(created_at<? OR (created_at=? AND id<?))");
            parameters.add(position.createdAt());
            parameters.add(position.createdAt());
            parameters.add(position.id());
        }
        String where = predicates.isEmpty() ? "" : " WHERE " + String.join(" AND ", predicates);
        parameters.add(size + 1);
        List<WorkOrderSummary> rows = jdbc.query("SELECT " + SUMMARY_COLUMNS + " FROM mes_work_orders" + where
                + " ORDER BY created_at DESC,id DESC LIMIT ?", SUMMARY, parameters.toArray());
        boolean hasMore = rows.size() > size;
        List<WorkOrderSummary> items = hasMore ? rows.subList(0, size) : rows;
        String nextCursor = hasMore ? cursors.encode(items.getLast(), status) : null;
        return new CursorPage<>(items, nextCursor, hasMore);
    }

    public Page<History> history(String id, int page, int size) {
        long offset = pagination.offset(page, size);
        get(id);
        Long count = jdbc.queryForObject("SELECT COUNT(*) FROM mes_work_order_history WHERE order_id=?", Long.class, id);
        List<History> items = jdbc.query("SELECT id,action,from_status,to_status,actor,comment,created_at"
                + " FROM mes_work_order_history WHERE order_id=? ORDER BY version LIMIT ? OFFSET ?",
                (row, index) -> new History(row.getString("id"), row.getString("action"), row.getString("from_status"),
                        row.getString("to_status"), row.getString("actor"), row.getString("comment"),
                        Instant.ofEpochMilli(row.getLong("created_at"))), id, size, offset);
        return new Page<>(items, count == null ? 0 : count, page, size);
    }
    private void history(WorkOrder order,String action,String from,String actor,String comment) {
        jdbc.update("INSERT INTO mes_work_order_history(id,order_id,action,from_status,to_status,actor,comment,version,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            UUID.randomUUID().toString(),order.id(),action,from,order.status().name(),actor,comment,order.version(),System.currentTimeMillis());
    }
    private WorkOrder idempotent(String scope,String key,Object payload,Supplier<WorkOrder> operation) {
        if(key==null || !key.matches("[a-zA-Z0-9._:-]{1,128}")) throw new BusinessException(HttpStatus.BAD_REQUEST,"INVALID_IDEMPOTENCY_KEY","Idempotency-Key must contain 1..128 safe characters");
        String fingerprint=sha(json(payload));
        try {
            return tx.execute(ignored->{
                jdbc.update("INSERT INTO mes_idempotency(scope,request_key,fingerprint,response_json,created_at) VALUES(?,?,?,'{}',?)",scope,key,fingerprint,System.currentTimeMillis());
                WorkOrder result=operation.get();
                jdbc.update("UPDATE mes_idempotency SET response_json=? WHERE scope=? AND request_key=?",json(result),scope,key);
                return result;
            });
        } catch(DuplicateKeyException e) {
            var rows=jdbc.queryForList("SELECT fingerprint,response_json FROM mes_idempotency WHERE scope=? AND request_key=?",scope,key);
            if(rows.isEmpty()) throw BusinessException.conflict("Work order already exists for this run and device");
            if(!fingerprint.equals(rows.getFirst().get("fingerprint"))) throw BusinessException.conflict("Idempotency-Key was already used for a different request");
            metrics.counter("mes.idempotency.replays").increment();
            try { return json.readValue((String)rows.getFirst().get("response_json"),WorkOrder.class); }
            catch(JsonProcessingException error) { throw new IllegalStateException("Persisted idempotency response cannot be decoded",error); }
        }
    }
    private String json(Object value) { try{return json.writeValueAsString(value);}catch(JsonProcessingException e){throw new IllegalStateException(e);} }
    private static String sha(String text) { try{return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(text.getBytes(StandardCharsets.UTF_8)));}catch(Exception e){throw new IllegalStateException(e);} }
    private static void requireSupervisor(Actor actor) {if(!actor.supervisor()) throw BusinessException.forbidden("Supervisor approval required");}
    private static void requireAssignee(WorkOrder order,Actor actor) {if(!actor.name().equals(order.assignee()))throw BusinessException.forbidden("Only assigned technician may perform this action");}
    private static void requireStatus(WorkOrder order,Status expected) {if(order.status()!=expected)throw BusinessException.conflict("Action is not allowed from current status "+order.status());}
    private static void validateDeviceLine(CreateOrder request) {
        var device = DEVICE.matcher(Objects.toString(request.deviceId(), ""));
        var line = LINE.matcher(Objects.toString(request.lineId(), ""));
        if (!device.matches() || !line.matches() || !device.group(1).equals(line.group(1))) {
            throw new BusinessException(HttpStatus.BAD_REQUEST, "DEVICE_LINE_MISMATCH",
                    "Device and line identifiers must be valid and refer to the same line");
        }
    }

    private static WorkOrderSummary mapSummary(ResultSet row) throws SQLException {
        return new WorkOrderSummary(row.getString("id"), row.getString("run_id"), row.getString("device_id"),
                row.getString("line_id"), row.getString("title"), Priority.valueOf(row.getString("priority")),
                Status.valueOf(row.getString("status")), row.getString("assignee"), row.getLong("version"),
                row.getString("created_by"), Instant.ofEpochMilli(row.getLong("created_at")),
                Instant.ofEpochMilli(row.getLong("updated_at")));
    }
    private static WorkOrder mapOrder(ResultSet rs) throws SQLException {
        return new WorkOrder(rs.getString("id"),rs.getString("run_id"),rs.getString("device_id"),rs.getString("line_id"),rs.getString("title"),rs.getString("description"),Priority.valueOf(rs.getString("priority")),Status.valueOf(rs.getString("status")),rs.getString("assignee"),rs.getLong("version"),rs.getString("created_by"),Instant.ofEpochMilli(rs.getLong("created_at")),Instant.ofEpochMilli(rs.getLong("updated_at")));
    }
}
