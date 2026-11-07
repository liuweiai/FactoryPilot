package com.factorypilot.core;

import jakarta.servlet.http.HttpServletRequest;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.dao.DataAccessException;
import org.springframework.dao.DataAccessResourceFailureException;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.dao.RecoverableDataAccessException;
import org.springframework.dao.TransientDataAccessException;
import org.springframework.http.ResponseEntity;
import org.springframework.http.converter.HttpMessageNotReadableException;
import org.springframework.web.bind.MethodArgumentNotValidException;
import org.springframework.web.bind.MissingRequestHeaderException;
import org.springframework.web.bind.MissingServletRequestParameterException;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.method.annotation.MethodArgumentTypeMismatchException;

@RestControllerAdvice
public class ApiErrors {
    private static final Logger LOG = LoggerFactory.getLogger(ApiErrors.class);

    public record ErrorResponse(String code, String message, String traceId) {}

    @ExceptionHandler(BusinessException.class)
    ResponseEntity<ErrorResponse> business(BusinessException exception, HttpServletRequest request) {
        return response(exception.status.value(), exception.code, exception.getMessage(), request);
    }

    @ExceptionHandler({
            MethodArgumentNotValidException.class, HttpMessageNotReadableException.class,
            MissingRequestHeaderException.class, MethodArgumentTypeMismatchException.class,
            MissingServletRequestParameterException.class})
    ResponseEntity<ErrorResponse> invalid(Exception exception, HttpServletRequest request) {
        return response(400, "VALIDATION_ERROR",
                "Invalid request fields, version or Idempotency-Key", request);
    }

    @ExceptionHandler({
            TransientDataAccessException.class, DataAccessResourceFailureException.class,
            RecoverableDataAccessException.class})
    ResponseEntity<ErrorResponse> unavailable(DataAccessException exception, HttpServletRequest request) {
        logDatabaseFailure(exception, request);
        return response(503, "DATABASE_UNAVAILABLE",
                "Database temporarily unavailable; retry with the same Idempotency-Key", request);
    }

    @ExceptionHandler(DataIntegrityViolationException.class)
    ResponseEntity<ErrorResponse> integrity(DataIntegrityViolationException exception, HttpServletRequest request) {
        logDatabaseFailure(exception, request);
        return response(409, "DATA_CONFLICT", "Request conflicts with a persisted business constraint", request);
    }

    @ExceptionHandler(DataAccessException.class)
    ResponseEntity<ErrorResponse> database(DataAccessException exception, HttpServletRequest request) {
        logDatabaseFailure(exception, request);
        return response(500, "DATABASE_ERROR", "Unexpected database error; provide the trace identifier", request);
    }

    @ExceptionHandler(RuntimeException.class)
    ResponseEntity<ErrorResponse> unexpected(RuntimeException exception, HttpServletRequest request) {
        LOG.error("Core request failed traceId={} errorType={}",
                CoreTraceFilter.traceId(request), exception.getClass().getSimpleName());
        return response(500, "INTERNAL_ERROR", "Unexpected service error; provide the trace identifier", request);
    }

    private static void logDatabaseFailure(DataAccessException exception, HttpServletRequest request) {
        // Exception messages/SQL values can contain secrets. Retain safe cause types only.
        Throwable cause = exception.getMostSpecificCause();
        LOG.warn("Database request failed traceId={} errorType={} causeType={}",
                CoreTraceFilter.traceId(request), exception.getClass().getSimpleName(),
                cause.getClass().getSimpleName());
    }

    private static ResponseEntity<ErrorResponse> response(
            int status, String code, String message, HttpServletRequest request) {
        return ResponseEntity.status(status).body(
                new ErrorResponse(code, message, CoreTraceFilter.traceId(request)));
    }
}
