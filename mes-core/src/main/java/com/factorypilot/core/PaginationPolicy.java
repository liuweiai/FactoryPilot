package com.factorypilot.core;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Component;

@Component
public class PaginationPolicy {
    private final long maxOffset;

    public PaginationPolicy(@Value("${factorypilot.max-page-offset:10000}") long maxOffset) {
        if (maxOffset < 0 || maxOffset > 1_000_000) {
            throw new IllegalArgumentException("Maximum page offset must be 0..1000000");
        }
        this.maxOffset = maxOffset;
    }

    public void validateSize(int size) {
        if (size < 1 || size > 100) {
            throw invalid("size must be 1..100");
        }
    }

    public long offset(int page, int size) {
        validateSize(size);
        long offset = (long) page * size;
        if (page < 0 || offset > maxOffset) {
            throw invalid("Page offset exceeds the configured bound; use cursor pagination");
        }
        return offset;
    }

    private static BusinessException invalid(String message) {
        return new BusinessException(HttpStatus.BAD_REQUEST, "INVALID_PAGE", message);
    }
}
