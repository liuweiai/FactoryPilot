package com.factorypilot.gateway.web;

import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;
import org.springframework.web.server.ServerWebExchange;
import org.springframework.web.server.WebFilter;
import org.springframework.web.server.WebFilterChain;
import reactor.core.publisher.Mono;
import java.util.UUID;

@Component @Order(Ordered.HIGHEST_PRECEDENCE)
public class TraceWebFilter implements WebFilter {
    @Override public Mono<Void> filter(ServerWebExchange exchange,WebFilterChain chain){
        String supplied=exchange.getRequest().getHeaders().getFirst("X-Request-ID");
        String traceId=supplied!=null&&supplied.matches("[a-zA-Z0-9_-]{1,64}")?supplied:UUID.randomUUID().toString();
        exchange.getAttributes().put("traceId",traceId);exchange.getResponse().getHeaders().set("X-Request-ID",traceId);
        return chain.filter(exchange).contextWrite(context->context.put("traceId",traceId));
    }
}
