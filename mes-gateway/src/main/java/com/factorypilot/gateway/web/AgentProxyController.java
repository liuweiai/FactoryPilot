package com.factorypilot.gateway.web;

import org.springframework.core.ParameterizedTypeReference;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.http.codec.ServerSentEvent;
import org.springframework.security.core.Authentication;
import org.springframework.http.HttpStatus;
import org.springframework.web.server.ResponseStatusException;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.reactive.function.client.WebClient;
import reactor.core.publisher.Flux;
import reactor.core.publisher.Mono;

import java.util.Map;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Qualifier;
import com.factorypilot.gateway.config.ProxyProperties;

@RestController
@RequestMapping("/api/runs")
public class AgentProxyController {
    private com.factorypilot.gateway.security.AgentAdmissionService admission;
    private final WebClient agentClient;
    private final WebClient sseClient;
    private final JsonProxy proxy;

    public AgentProxyController(WebClient agentWebClient) {
        this(agentWebClient,agentWebClient,new JsonProxy(new ProxyProperties()));
    }
    @Autowired
    public AgentProxyController(@Qualifier("agentWebClient") WebClient agentWebClient,
            @Qualifier("agentSseWebClient") WebClient sseClient,JsonProxy proxy,
            com.factorypilot.gateway.security.AgentAdmissionService admission){this(agentWebClient,sseClient,proxy);this.admission=admission;}
    public AgentProxyController(WebClient agentWebClient,WebClient sseClient,JsonProxy proxy){this.agentClient=agentWebClient;this.sseClient=sseClient;this.proxy=proxy;}

    @PostMapping
    public Mono<ResponseEntity<String>> createRun(@RequestBody Map<String, Object> body,
            @org.springframework.web.bind.annotation.RequestHeader(value="Idempotency-Key",required=false) String key,
            Authentication authentication) {
        String actor=authentication.getName();
        if(key!=null && (key.length()>128 || !key.matches("[!-~]+")))
            return Mono.error(new GatewayException(org.springframework.http.HttpStatus.BAD_REQUEST,"INVALID_IDEMPOTENCY_KEY","Invalid Idempotency-Key"));
        Mono<Void> accepted=admission==null?Mono.empty():admission.admit(actor);
        return accepted.then(Mono.defer(()->proxy.forward(agentClient.post().uri("/api/runs")
                .header("X-Actor-Id",actor).headers(headers->{if(key!=null)headers.set("Idempotency-Key",key);})
                .contentType(MediaType.APPLICATION_JSON).bodyValue(body),"agent")));
    }

    @GetMapping
    public Mono<ResponseEntity<String>> listRuns(@RequestParam(defaultValue = "30") int limit) {
        return proxy.forward(agentClient.get().uri(builder -> builder.path("/api/runs").queryParam("limit", limit).build()),"agent");
    }

    @GetMapping("/{runId}")
    public Mono<ResponseEntity<String>> getRun(@PathVariable String runId) {
        return proxy.forward(agentClient.get().uri("/api/runs/{id}", runId),"agent");
    }

    @PostMapping("/{runId}/approval")
    public Mono<ResponseEntity<String>> approve(
            @PathVariable String runId,
            @RequestBody Map<String, Object> body,
            Authentication authentication
    ) {
        body.put("approver", authentication.getName());
        return proxy.forward(agentClient.post().uri("/api/runs/{id}/approval", runId)
                .contentType(MediaType.APPLICATION_JSON).bodyValue(body),"agent");
    }

    @GetMapping(value = "/{runId}/events", produces = MediaType.TEXT_EVENT_STREAM_VALUE)
    public Flux<ServerSentEvent<String>> events(
            @PathVariable String runId,
            @RequestParam(defaultValue = "0") long after,
            @RequestHeader(value = "Last-Event-ID", required = false) String lastEventId
    ) {
        long cursor = resolveEventCursor(after, lastEventId);
        return sseClient.get()
                .uri(builder -> builder.path("/api/runs/{id}/events").queryParam("after", cursor).build(runId))
                .accept(MediaType.TEXT_EVENT_STREAM)
                .retrieve()
                .bodyToFlux(new ParameterizedTypeReference<ServerSentEvent<String>>() {});
    }

    private static long resolveEventCursor(long after, String lastEventId) {
        long maximum = 9007199254740991L;
        if (after < 0 || after > maximum) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "after 超出事件游标范围");
        }
        if (lastEventId == null || lastEventId.isEmpty()) return after;
        String value = lastEventId.trim();
        if (!value.matches("[0-9]{1,16}")) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "Last-Event-ID 必须为非负安全整数");
        }
        long cursor = Long.parseLong(value);
        if (cursor > maximum) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "Last-Event-ID 超出事件游标范围");
        }
        return Math.max(after, cursor);
    }

}
