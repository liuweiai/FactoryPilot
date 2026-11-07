package com.factorypilot.core;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Component;
import java.util.Base64;
import java.io.IOException;
import java.util.Objects;
import static com.factorypilot.core.Models.*;

/** A versioned opaque position bound to the filter that produced it. */
@Component
public class WorkOrderCursor {
    private static final String ORDER_ID = "WO-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";
    private final ObjectMapper json;

    public WorkOrderCursor(ObjectMapper json) {
        this.json = json;
    }

    public record Position(int version, long createdAt, String id, String status) {}

    public String encode(WorkOrderSummary order, Status filter) {
        try {
            Position position = new Position(1, order.createdAt().toEpochMilli(), order.id(), filterName(filter));
            return Base64.getUrlEncoder().withoutPadding().encodeToString(json.writeValueAsBytes(position));
        } catch (JsonProcessingException exception) {
            throw new IllegalStateException("Unable to encode work order cursor", exception);
        }
    }

    public Position decode(String token, Status filter) {
        if (token == null) {
            return null;
        }
        if (!token.matches("[A-Za-z0-9_-]{1,512}")) {
            throw invalid();
        }
        try {
            Position position = json.readValue(Base64.getUrlDecoder().decode(token), Position.class);
            if (position.version() != 1 || position.createdAt() < 0 || position.id() == null
                    || !position.id().matches(ORDER_ID)
                    || !Objects.equals(position.status(), filterName(filter))) {
                throw invalid();
            }
            return position;
        } catch (IOException | IllegalArgumentException exception) {
            throw invalid();
        }
    }

    private static String filterName(Status filter) {
        return filter == null ? "ALL" : filter.name();
    }

    private static BusinessException invalid() {
        return new BusinessException(HttpStatus.BAD_REQUEST, "INVALID_CURSOR", "Invalid cursor or changed status filter");
    }
}
