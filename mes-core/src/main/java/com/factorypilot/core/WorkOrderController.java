package com.factorypilot.core;

import jakarta.validation.Valid;
import org.springframework.security.core.Authentication;
import org.springframework.web.bind.annotation.*;
import java.util.List;
import static com.factorypilot.core.Models.*;

@RestController
public class WorkOrderController {
    private final WorkOrderService orders;
    private final OutboxService outbox;
    private final AgentClient agent;
    public WorkOrderController(WorkOrderService orders,OutboxService outbox,AgentClient agent) {this.orders=orders;this.outbox=outbox;this.agent=agent;}
    @GetMapping("/api/work-orders")
    public Page<WorkOrderSummary> list(@RequestParam(defaultValue="0") int page,@RequestParam(defaultValue="20") int size,@RequestParam(required=false) Status status) {return orders.list(page,size,status);}
    @GetMapping("/api/work-orders/cursor")
    public CursorPage<WorkOrderSummary> cursor(@RequestParam(defaultValue="20") int size,
            @RequestParam(required=false) Status status, @RequestParam(required=false) String cursor) {
        return orders.cursor(size, status, cursor);
    }
    @PostMapping("/api/work-orders")
    public WorkOrder create(@Valid @RequestBody CreateOrder body,@RequestHeader("Idempotency-Key") String key,Authentication auth) {return orders.create(body,null,actor(auth),key);}
    @GetMapping("/api/work-orders/{id}")
    public WorkOrder get(@PathVariable String id) {return orders.get(id);}
    @GetMapping("/api/work-orders/{id}/history")
    public Page<History> history(@PathVariable String id, @RequestParam(defaultValue="0") int page,
            @RequestParam(defaultValue="20") int size) {return orders.history(id, page, size);}
    @PostMapping("/api/work-orders/{id}/transitions")
    public WorkOrder transition(@PathVariable String id,@Valid @RequestBody Transition body,@RequestHeader("Idempotency-Key") String key,Authentication auth) {return orders.transition(id,body,actor(auth),key);}
    @PostMapping("/internal/work-orders")
    public WorkOrder createAgent(@Valid @RequestBody AgentCreateOrder body) {
        // Shared-MySQL mode authorizes from the locked resource transaction.
        // Split H2/SQLite demo mode retains the separate, non-atomic HTTP check.
        String actor=orders.enforcesAgentFence()?null:agent.approvedActor(body);
        return orders.createAgent(body,actor);
    }
    @GetMapping("/internal/work-orders")
    public List<WorkOrder> byRun(@RequestParam String runId) {
        if(!runId.matches("[a-zA-Z0-9_-]{1,64}"))throw new BusinessException(org.springframework.http.HttpStatus.BAD_REQUEST,"INVALID_RUN_ID","Invalid run identifier");
        return orders.byRun(runId);
    }
    @GetMapping("/api/outbox")
    public Page<OutboxItem> outbox(@RequestParam(defaultValue="0") int page,@RequestParam(defaultValue="20") int size) {return outbox.list(page,size);}
    @PostMapping("/api/outbox/{id}/retry")
    public java.util.Map<String,String> retry(@PathVariable String id) {outbox.retry(id);return java.util.Map.of("status","PENDING");}
    private static Actor actor(Authentication auth) {return new Actor(auth.getName(),auth.getAuthorities().stream().anyMatch(a->a.getAuthority().equals("ROLE_SUPERVISOR")||a.getAuthority().equals("ROLE_ADMIN")));}
}
