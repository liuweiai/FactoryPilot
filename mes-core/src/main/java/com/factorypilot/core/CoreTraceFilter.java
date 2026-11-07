package com.factorypilot.core;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.slf4j.MDC;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;
import java.io.IOException;
import java.util.UUID;

@Component
@Order(Ordered.HIGHEST_PRECEDENCE)
public class CoreTraceFilter extends OncePerRequestFilter {
    private static final String ATTRIBUTE = CoreTraceFilter.class.getName() + ".traceId";

    @Override
    protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response, FilterChain chain)
            throws ServletException, IOException {
        String supplied = request.getHeader("X-Trace-Id");
        String trace = supplied != null && supplied.matches("[A-Za-z0-9._-]{1,100}")
                ? supplied : UUID.randomUUID().toString();
        request.setAttribute(ATTRIBUTE, trace);
        response.setHeader("X-Trace-Id", trace);
        String previous = MDC.get("traceId");
        MDC.put("traceId", trace);
        try {
            chain.doFilter(request, response);
        } finally {
            if (previous == null) {
                MDC.remove("traceId");
            } else {
                MDC.put("traceId", previous);
            }
        }
    }

    static String traceId(HttpServletRequest request) {
        Object trace = request.getAttribute(ATTRIBUTE);
        if (trace instanceof String value) {
            return value;
        }
        String generated = UUID.randomUUID().toString();
        request.setAttribute(ATTRIBUTE, generated);
        return generated;
    }
}
