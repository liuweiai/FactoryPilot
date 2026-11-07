package com.factorypilot.gateway.web;

import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.reactive.function.client.WebClient;
import reactor.core.publisher.Mono;
import org.springframework.beans.factory.annotation.Qualifier;

@RestController
@RequestMapping("/api/audit-logs")
public class AuditProxyController {
    private final WebClient agentClient;
    private final JsonProxy proxy;

    public AuditProxyController(@Qualifier("agentWebClient") WebClient agentWebClient,JsonProxy proxy) {
        this.agentClient = agentWebClient;this.proxy=proxy;
    }

    @GetMapping
    public Mono<ResponseEntity<String>> listAuditLogs(
            @RequestParam(defaultValue = "100") int limit,
            @RequestParam(name = "run_id", required = false) String runId
    ) {
        return proxy.forward(agentClient.get()
                .uri(builder -> {
                    builder.path("/api/audit-logs").queryParam("limit", limit);
                    if (runId != null && !runId.trim().isEmpty()) {
                        builder.queryParam("run_id", runId);
                    }
                    return builder.build();
                }),"agent");
    }

}
