package com.factorypilot.core;

import org.junit.jupiter.api.Test;
import org.springframework.dao.DataAccessResourceFailureException;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.jdbc.BadSqlGrammarException;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;
import java.sql.SQLException;
import static org.assertj.core.api.Assertions.*;

class ApiErrorsTest {
    @Test void errorsDistinguishTransientIntegrityAndProgrammingFailuresWithoutExposingSql() {
        ApiErrors errors = new ApiErrors();
        var request = new MockHttpServletRequest();
        var unavailable = errors.unavailable(new DataAccessResourceFailureException("password=secret"), request);
        assertThat(unavailable.getStatusCode().value()).isEqualTo(503);
        assertThat(unavailable.getBody().traceId()).isNotBlank();
        var conflict = errors.integrity(new DataIntegrityViolationException("private-sql-value"), request);
        assertThat(conflict.getStatusCode().value()).isEqualTo(409);
        var unexpected = errors.database(new BadSqlGrammarException("task", "private-sql", new SQLException("password=secret")), request);
        assertThat(unexpected.getStatusCode().value()).isEqualTo(500);
        assertThat(unexpected.getBody().message()).doesNotContain("private-sql", "secret");
        assertThat(unexpected.getBody().traceId()).isEqualTo(unavailable.getBody().traceId());
    }

    @Test void traceFilterReusesOnlySafeIdentifiers() throws Exception {
        var filter = new CoreTraceFilter();
        var safeRequest = new MockHttpServletRequest();
        var safeResponse = new MockHttpServletResponse();
        safeRequest.addHeader("X-Trace-Id", "trace-valid_123");
        filter.doFilter(safeRequest, safeResponse, (request, response) -> {});
        assertThat(safeResponse.getHeader("X-Trace-Id")).isEqualTo("trace-valid_123");
        var invalidRequest = new MockHttpServletRequest();
        var invalidResponse = new MockHttpServletResponse();
        invalidRequest.addHeader("X-Trace-Id", "invalid header value");
        filter.doFilter(invalidRequest, invalidResponse, (request, response) -> {});
        assertThat(invalidResponse.getHeader("X-Trace-Id")).doesNotContain(" ");
        assertThat(org.slf4j.MDC.get("traceId")).isNull();
    }
}
