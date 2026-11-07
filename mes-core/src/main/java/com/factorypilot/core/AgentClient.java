package com.factorypilot.core;

import com.fasterxml.jackson.databind.JsonNode;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.http.client.JdkClientHttpRequestFactory;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientException;
import java.net.http.HttpClient;
import java.time.Duration;
import java.util.Map;
import static com.factorypilot.core.Models.*;

@Component
public class AgentClient {
    private final RestClient client;
    public AgentClient(@Value("${factorypilot.agent-url}") String url,@Value("${factorypilot.gateway-secret}") String secret) {
        // Uvicorn's HTTP/1.1 server does not accept JDK HttpClient's default h2c upgrade.
        var factory=new JdkClientHttpRequestFactory(HttpClient.newBuilder().version(HttpClient.Version.HTTP_1_1)
            .connectTimeout(Duration.ofSeconds(3)).build());
        factory.setReadTimeout(Duration.ofSeconds(5));
        client=RestClient.builder().baseUrl(url).requestFactory(factory).defaultHeader("X-Gateway-Secret",secret).build();
    }
    public String approvedActor(AgentCreateOrder order) {
        JsonNode run;
        try { run=client.get().uri("/api/runs/{id}",order.runId()).retrieve().body(JsonNode.class); }
        catch(RestClientException e) { throw new BusinessException(HttpStatus.SERVICE_UNAVAILABLE,"APPROVAL_UNAVAILABLE","Unable to verify durable Agent approval"); }
        if(run==null || !order.runId().equals(run.path("id").asText()) || !run.path("approval").path("approved").asBoolean(false)
            || run.path("approval").path("approval_id").asText().isBlank()
            || run.path("approval").path("approver").asText().isBlank()
            || !order.deviceId().equals(run.path("state").path("device_id").asText())
            || !order.lineId().equals(run.path("line_id").asText())) {
            throw BusinessException.forbidden("No matching durable approval for this run, device and line");
        }
        return ExecutionFence.verifyApprovedAction(run.path("line_id").asText(),run.path("state"),run.path("approval"),order,false);
    }
    public void deliver(OutboxEvent event) {
        // Explicit ISO envelope is independent of RestClient's default Jackson configuration.
        client.post().uri("/api/internal/mes-events").body(Map.of("eventId",event.eventId(),
            "aggregateId",event.aggregateId(),"eventType",event.eventType(),"payload",event.payload(),
            "occurredAt",event.occurredAt().toString())).retrieve().toBodilessEntity();
    }
}
