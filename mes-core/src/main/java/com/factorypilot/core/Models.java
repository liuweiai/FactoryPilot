package com.factorypilot.core;

import jakarta.validation.constraints.*;
import jakarta.validation.Valid;
import com.fasterxml.jackson.annotation.JsonProperty;
import java.time.Instant;
import java.util.List;

public final class Models {
    private Models() {}
    public enum Status { CREATED, ASSIGNED, IN_PROGRESS, PENDING_VERIFICATION, CLOSED, CANCELLED }
    public enum Action { CLAIM, START, SUBMIT, VERIFY, REJECT, CANCEL }
    public enum Priority { P1, P2, P3 }
    public record CreateOrder(
        @NotBlank @Pattern(regexp="DEV-L\\d{2}-LASER") String deviceId,
        @NotBlank @Pattern(regexp="LINE-\\d{2}") String lineId,
        @NotBlank @Size(min=4,max=160) String title,
        @NotBlank @Size(min=10,max=2000) String description,
        @NotNull Priority priority) {}
    public record AgentCreateOrder(
        @NotBlank @Pattern(regexp="[a-zA-Z0-9_-]{1,64}") String runId,
        @NotBlank @Pattern(regexp="DEV-L\\d{2}-LASER") String deviceId,
        @NotBlank @Pattern(regexp="LINE-\\d{2}") String lineId,
        @NotBlank @Size(min=4,max=160) String title,
        @NotBlank @Size(min=10,max=2000) String description,
        @NotNull Priority priority,
        @Valid ExecutionMetadata execution) {
        public AgentCreateOrder(String runId,String deviceId,String lineId,String title,String description,Priority priority) {
            this(runId,deviceId,lineId,title,description,priority,null);
        }
        public CreateOrder order() { return new CreateOrder(deviceId,lineId,title,description,priority); }
    }
    public record ExecutionMetadata(
        @NotBlank @Size(max=64) String owner,
        @NotNull @Min(1) Long generation,
        @JsonProperty("task_id") @Size(max=160) String taskId,
        @JsonProperty("approval_id") @NotBlank @Size(max=100) String approvalId,
        @JsonProperty("plan_hash") @Pattern(regexp="[0-9a-f]{64}") String planHash) {}
    public record Transition(@NotNull @Min(0) Long version, @NotNull Action action, @NotBlank @Size(max=1000) String comment) {}
    public record WorkOrder(String id,String runId,String deviceId,String lineId,String title,String description,
        Priority priority,Status status,String assignee,long version,String createdBy,Instant createdAt,Instant updatedAt) {}
    public record History(String id,String action,String fromStatus,String toStatus,String actor,String comment,Instant createdAt) {}
    /** List projection avoids fetching and serializing the potentially large description. */
    public record WorkOrderSummary(
            String id, String runId, String deviceId, String lineId, String title,
            Priority priority, Status status, String assignee, long version,
            String createdBy, Instant createdAt, Instant updatedAt) {}

    public record Page<T>(List<T> items, long total, int page, int size) {
        public Page {
            items = List.copyOf(items);
        }
    }

    public record CursorPage<T>(List<T> items, String nextCursor, boolean hasMore) {
        public CursorPage {
            items = List.copyOf(items);
        }
    }
    public record Actor(String name,boolean supervisor) {}
    public record OutboxItem(String id,String aggregateId,String eventType,String status,int attempts,
        Instant availableAt,Instant leaseUntil,String lastError,Instant createdAt,Instant deliveredAt) {}
    public record OutboxEvent(String eventId,String aggregateId,String eventType,Object payload,Instant occurredAt) {}
}
