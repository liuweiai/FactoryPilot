package com.factorypilot.gateway.web;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Qualifier;
import com.factorypilot.gateway.config.ProxyProperties;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.security.oauth2.server.resource.authentication.JwtAuthenticationToken;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.reactive.function.client.WebClient;
import reactor.core.publisher.Mono;


/** Explicit route allowlist: internal service credentials never cross the gateway. */
@RestController
public class WorkOrderProxyController {
    private final WebClient core;
    private final JsonProxy proxy;

    @Autowired
    public WorkOrderProxyController(@Qualifier("coreWebClient") WebClient core,JsonProxy proxy) {this.core=core;this.proxy=proxy;}

    public WorkOrderProxyController(WebClient core) { this(core,new JsonProxy(new ProxyProperties())); }

    @GetMapping("/api/work-orders")
    public Mono<ResponseEntity<String>> list(@RequestParam(defaultValue = "0") int page,
            @RequestParam(defaultValue = "20") int size,
            @RequestParam(required = false) String status, JwtAuthenticationToken principal) {
        return forward(core.get().uri(builder -> {
            builder.path("/api/work-orders").queryParam("page", page).queryParam("size", size);
            if (status != null && !status.isEmpty()) builder.queryParam("status", status);
            return builder.build();
        }), principal, null, null);
    }

    @GetMapping("/api/work-orders/cursor")
    public Mono<ResponseEntity<String>> cursor(@RequestParam(defaultValue="20") int size,
            @RequestParam(required=false) String status,@RequestParam(required=false) String cursor,JwtAuthenticationToken principal){
        return forward(core.get().uri(builder->{builder.path("/api/work-orders/cursor").queryParam("size",size);
            if(status!=null&&!status.isEmpty())builder.queryParam("status",status);
            if(cursor!=null&&!cursor.isEmpty())builder.queryParam("cursor",cursor);
            return builder.build();}),principal,null,null);
    }

    @PostMapping("/api/work-orders")
    public Mono<ResponseEntity<String>> create(@RequestBody String body,
            @RequestHeader(value = "Idempotency-Key", required = false) String key,
            JwtAuthenticationToken principal) {
        return forward(core.post().uri("/api/work-orders"), principal, key, body);
    }

    @GetMapping("/api/work-orders/{id:[A-Za-z0-9-]{1,64}}")
    public Mono<ResponseEntity<String>> detail(@PathVariable String id,
            org.springframework.web.server.ServerWebExchange exchange, JwtAuthenticationToken principal) {
        return forward(core.get().uri("/api/work-orders/{id}", id), principal, null, null);
    }

    @GetMapping("/api/work-orders/{id:[A-Za-z0-9-]{1,64}}/history")
    public Mono<ResponseEntity<String>> history(@PathVariable String id,@RequestParam(defaultValue="0") int page,
            @RequestParam(defaultValue="20") int size,JwtAuthenticationToken principal){
        return forward(core.get().uri(builder->builder.path("/api/work-orders/{id}/history").queryParam("page",page).queryParam("size",size).build(id)),principal,null,null);
    }

    @PostMapping("/api/work-orders/{id:[A-Za-z0-9-]{1,64}}/transitions")
    public Mono<ResponseEntity<String>> transition(@PathVariable String id, @RequestBody String body,
            @RequestHeader(value = "Idempotency-Key", required = false) String key,
            JwtAuthenticationToken principal) {
        return forward(core.post().uri("/api/work-orders/{id}/transitions", id), principal, key, body);
    }

    @PostMapping("/api/work-orders/{id:[A-Za-z0-9-]{1,64}}/demo-inspections")
    public Mono<ResponseEntity<String>> inspectDemoBatch(@PathVariable String id,
            @RequestBody String body, JwtAuthenticationToken principal) {
        return forward(core.post().uri("/api/work-orders/{id}/demo-inspections", id), principal, null, body);
    }

    @GetMapping("/api/outbox")
    public Mono<ResponseEntity<String>> outbox(@RequestParam(defaultValue = "0") int page,
            @RequestParam(defaultValue = "20") int size, JwtAuthenticationToken principal) {
        return forward(core.get().uri(builder -> builder.path("/api/outbox")
                .queryParam("page", page).queryParam("size", size).build()), principal, null, null);
    }

    @PostMapping("/api/outbox/{id:[A-Za-z0-9-]{1,64}}/retry")
    public Mono<ResponseEntity<String>> retry(@PathVariable String id, JwtAuthenticationToken principal) {
        return forward(core.post().uri("/api/outbox/{id}/retry", id), principal, null, "{}");
    }

    private Mono<ResponseEntity<String>> forward(WebClient.RequestHeadersSpec<?> request,
            JwtAuthenticationToken principal, String key, String body) {
        request.header(HttpHeaders.AUTHORIZATION, "Bearer " + principal.getToken().getTokenValue());
        if (key != null) request.header("Idempotency-Key", key);
        if (body != null) ((WebClient.RequestBodySpec) request).contentType(MediaType.APPLICATION_JSON).bodyValue(body);
        return proxy.forward(request,"mes-core");
    }
}
