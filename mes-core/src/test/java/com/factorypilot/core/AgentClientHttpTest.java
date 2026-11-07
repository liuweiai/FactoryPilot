package com.factorypilot.core;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpStatus;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;
import static com.factorypilot.core.Models.*;
import static org.assertj.core.api.Assertions.*;

class AgentClientHttpTest {
    @Test void outboxUsesHttp11JsonIsoTimestampAndTrustedHeaderOnTheWire() throws Exception {
        var protocol=new AtomicReference<String>();var upgrade=new AtomicReference<String>();
        var contentType=new AtomicReference<String>();var secret=new AtomicReference<String>();
        var payload=new AtomicReference<String>();
        var server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);
        server.createContext("/api/internal/mes-events",exchange->{
            protocol.set(exchange.getProtocol());upgrade.set(exchange.getRequestHeaders().getFirst("Upgrade"));
            contentType.set(exchange.getRequestHeaders().getFirst("Content-Type"));secret.set(exchange.getRequestHeaders().getFirst("X-Gateway-Secret"));
            payload.set(new String(exchange.getRequestBody().readAllBytes(),StandardCharsets.UTF_8));
            byte[] response="{\"accepted\":true}".getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().set("Content-Type","application/json");exchange.sendResponseHeaders(200,response.length);
            exchange.getResponseBody().write(response);exchange.close();
        });
        server.start();
        try {
            var client=new AgentClient("http://127.0.0.1:"+server.getAddress().getPort(),"trusted-test-secret");
            client.deliver(new OutboxEvent("event-1","WO-1","WORK_ORDER_CREATED",Map.of("runId","run-1","version",0),Instant.parse("2026-11-06T02:00:00Z")));
            var json=new ObjectMapper().readTree(payload.get());
            assertThat(protocol.get()).isEqualTo("HTTP/1.1");assertThat(upgrade.get()).isNull();
            assertThat(contentType.get()).startsWith("application/json");assertThat(secret.get()).isEqualTo("trusted-test-secret");
            assertThat(json.path("occurredAt").asText()).isEqualTo("2026-11-06T02:00:00Z");
            assertThat(json.path("payload").path("runId").asText()).isEqualTo("run-1");
            assertThat(json.path("eventId").asText()).isEqualTo("event-1");
        } finally { server.stop(0); }
    }
    @Test void approvalMustMatchDurableRunDeviceLineAndPlannedPriority() throws Exception {
        var server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);
        server.createContext("/api/runs/run-1",exchange->{
            byte[] response="""
                {"id":"run-1","line_id":"LINE-02","approval":{"approval_id":"approval-1","approved":true,"approver":"supervisor"},
                 "state":{"device_id":"DEV-L02-LASER","action_plan":[{"tool":"action-mcp.create_maintenance_order","parameters":{"device_id":"DEV-L02-LASER","priority":"P1"}}]}}
                """.getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().set("Content-Type","application/json");exchange.sendResponseHeaders(200,response.length);
            exchange.getResponseBody().write(response);exchange.close();
        });server.start();
        try {
            var client=new AgentClient("http://127.0.0.1:"+server.getAddress().getPort(),"test-secret");
            assertThat(client.approvedActor(new AgentCreateOrder("run-1","DEV-L02-LASER","LINE-02","Inspect optics","Inspect and calibrate optical assembly",Priority.P1))).isEqualTo("supervisor");
            assertThatThrownBy(()->client.approvedActor(new AgentCreateOrder("run-1","DEV-L02-LASER","LINE-02","Inspect optics","Inspect and calibrate optical assembly",Priority.P2)))
                .isInstanceOfSatisfying(BusinessException.class,e->assertThat(e.status).isEqualTo(HttpStatus.FORBIDDEN));
            assertThatThrownBy(()->client.approvedActor(new AgentCreateOrder("run-1","DEV-L03-LASER","LINE-03","Inspect optics","Inspect and calibrate optical assembly",Priority.P1)))
                .isInstanceOf(BusinessException.class);
        } finally { server.stop(0); }
    }
}
