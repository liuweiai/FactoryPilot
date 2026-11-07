package com.factorypilot.gateway;

import com.factorypilot.gateway.web.WorkOrderProxyController;
import com.factorypilot.gateway.web.GatewayException;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpStatus;
import org.springframework.security.oauth2.jwt.Jwt;
import org.springframework.security.oauth2.server.resource.authentication.JwtAuthenticationToken;
import org.springframework.web.reactive.function.client.ClientRequest;
import org.springframework.web.reactive.function.client.ClientResponse;
import org.springframework.web.reactive.function.client.WebClient;
import reactor.core.publisher.Mono;

import java.io.IOException;
import java.util.concurrent.atomic.AtomicReference;

import static org.junit.jupiter.api.Assertions.*;

class WorkOrderProxyTest {
    private JwtAuthenticationToken principal() {
        return new JwtAuthenticationToken(Jwt.withTokenValue("signed-user-token").header("alg", "HS256")
                .claim("sub", "operator").build());
    }

    @Test
    void forwardsUserTokenAndIdempotencyKeyAndPreservesConflict() {
        AtomicReference<ClientRequest> sent = new AtomicReference<>();
        WebClient upstream = WebClient.builder().baseUrl("http://core.test").exchangeFunction(request -> {
            sent.set(request);
            return Mono.just(ClientResponse.create(HttpStatus.CONFLICT).header("Content-Type", "application/json")
                    .body("{\"code\":\"VERSION_CONFLICT\"}").build());
        }).build();
        WorkOrderProxyController controller = new WorkOrderProxyController(upstream);
        assertEquals(409, controller.transition("WO-123", "{\"version\":1,\"action\":\"CLAIM\"}",
                "stable-retry-key", principal()).block().getStatusCodeValue());
        assertEquals("/api/work-orders/WO-123/transitions", sent.get().url().getPath());
        assertEquals("Bearer signed-user-token", sent.get().headers().getFirst("Authorization"));
        assertEquals("stable-retry-key", sent.get().headers().getFirst("Idempotency-Key"));
        assertFalse(sent.get().headers().containsKey("X-Core-Secret"));
        assertFalse(sent.get().headers().containsKey("X-Gateway-Secret"));
    }

    @Test
    void coreOutageIsExplicitlyReportedAsRetryable() {
        WebClient upstream = WebClient.builder().baseUrl("http://core.test")
                .exchangeFunction(request -> Mono.error(new IOException("offline"))).build();
        GatewayException error=assertThrows(GatewayException.class,()->new WorkOrderProxyController(upstream).list(0, 20, null, principal()).block());
        assertEquals(503,error.getStatus().value());assertEquals("UPSTREAM_UNAVAILABLE",error.getCode());
    }

    @Test void cursorAndHistoryQueriesAreForwarded(){
        AtomicReference<ClientRequest> sent=new AtomicReference<>();
        WebClient upstream=WebClient.builder().baseUrl("http://core.test").exchangeFunction(request->{sent.set(request);return Mono.just(ClientResponse.create(HttpStatus.OK).body("{}").build());}).build();
        WorkOrderProxyController proxy=new WorkOrderProxyController(upstream);
        proxy.cursor(25,"CREATED","opaque-cursor",principal()).block();
        assertEquals("/api/work-orders/cursor",sent.get().url().getPath());assertEquals("size=25&status=CREATED&cursor=opaque-cursor",sent.get().url().getQuery());
        proxy.history("WO-123",2,20,principal()).block();assertEquals("page=2&size=20",sent.get().url().getQuery());
    }
}
