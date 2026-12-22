package com.factorypilot.core;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.security.core.Authentication;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.bind.annotation.*;

import java.math.BigDecimal;
import java.util.Locale;

/** Only the isolated H2 demo can originate synthetic post-acceptance observations. */
@RestController
@ConditionalOnProperty(name = "factorypilot.demo-inspections", havingValue = "true")
public class DemoInspectionController {
    private static final String EVENT = "QUALITY_BATCH_INSPECTED";
    private final WorkOrderService orders;
    private final OutboxService outbox;
    private final JdbcTemplate jdbc;
    private final ObjectMapper json;
    private final boolean isolated;

    public DemoInspectionController(WorkOrderService orders, OutboxService outbox, JdbcTemplate jdbc,
                                    ObjectMapper json, @Value("${spring.datasource.url}") String url) {
        this.orders = orders;
        this.outbox = outbox;
        this.jdbc = jdbc;
        this.json = json;
        String path = url.split(";", 2)[0].replace('\\', '/');
        isolated = path.startsWith("jdbc:h2:mem:") || (path.startsWith("jdbc:h2:file:")
                && path.matches(".*/\\.test-tmp/(demo-[a-f0-9]{32}|acceptance-[a-f0-9]{8})/mes-core"));
    }

    public record Receipt(int sequence, String batchId, boolean duplicate) {}
    private record Inspection(String runId, String lineId, String deviceId, String batchId, int sequence,
                              BigDecimal yieldRate, boolean criticalDefect, String reportedBy) {}

    @Transactional
    @PostMapping("/api/work-orders/{id}/demo-inspections")
    public Receipt recordBatch(@PathVariable String id, @RequestBody JsonNode body, Authentication auth) {
        if (!isolated || orders.enforcesAgentFence()) {
            throw new BusinessException(HttpStatus.NOT_FOUND, "DISABLED", "Demo inspections are disabled");
        }
        JsonNode seq = body.path("sequence"), rate = body.path("yieldRate"), defect = body.path("criticalDefect");
        if (!body.isObject() || body.size() != 3 || !seq.isIntegralNumber() || !seq.canConvertToInt()
                || seq.asInt() < 1 || !rate.isNumber() || !Double.isFinite(rate.asDouble())
                || rate.decimalValue().signum() < 0 || rate.decimalValue().compareTo(BigDecimal.valueOf(100)) > 0
                || rate.decimalValue().stripTrailingZeros().scale() > 2 || !defect.isBoolean()) {
            throw new BusinessException(HttpStatus.BAD_REQUEST, "INVALID_OBSERVATION",
                    "Supply the next sequence, yield from 0 to 100 with up to two decimals and a defect flag");
        }

        // The terminal work order version stays unchanged. Its subsequent outbox
        // positions are reserved for inspections. A retry addresses the same slot.
        jdbc.queryForList("SELECT id FROM mes_work_orders WHERE id=? FOR UPDATE", String.class, id);
        var order = orders.get(id);
        if (order.status() != Models.Status.CLOSED || order.runId() == null) {
            throw BusinessException.conflict("A verified Agent work order is required");
        }
        int sequence = seq.intValue();
        String batchId = String.format(Locale.ROOT, "SIM-%03d", sequence);
        Inspection observation = new Inspection(order.runId(), order.lineId(), order.deviceId(), batchId,
                sequence, rate.decimalValue().stripTrailingZeros(), defect.booleanValue(), auth.getName());
        long version = order.version() + sequence;
        var existing = jdbc.queryForList("""
                SELECT payload FROM mes_outbox WHERE aggregate_id=? AND aggregate_version=? AND event_type=?
                """, String.class, id, version, EVENT);
        if (!existing.isEmpty()) {
            try {
                if (existing.getFirst().equals(json.writeValueAsString(observation))) {
                    return new Receipt(sequence, batchId, true);
                }
            } catch (com.fasterxml.jackson.core.JsonProcessingException e) {
                throw new IllegalStateException("Cannot encode observation", e);
            }
            throw BusinessException.conflict("This batch already has a different reading");
        }
        var previous = jdbc.queryForList("""
                SELECT created_at FROM mes_outbox WHERE aggregate_id=? AND aggregate_version=? AND event_type=?
                """, Long.class, id, version - 1, sequence == 1 ? "WORK_ORDER_VERIFY" : EVENT);
        if (previous.isEmpty()) throw BusinessException.conflict("The preceding inspection or approval is missing");
        long observedAt = Math.max(System.currentTimeMillis(), previous.getFirst() + 1);
        outbox.append(id, version, EVENT, observation, observedAt);
        return new Receipt(sequence, batchId, false);
    }
}
