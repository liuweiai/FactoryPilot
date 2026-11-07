package com.factorypilot.gateway;

import com.factorypilot.gateway.web.AgentProxyController;
import com.factorypilot.gateway.web.GatewayException;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpStatus;
import org.springframework.security.oauth2.jwt.Jwt;
import org.springframework.security.oauth2.server.resource.authentication.JwtAuthenticationToken;
import org.springframework.web.reactive.function.client.ClientRequest;
import org.springframework.web.reactive.function.client.ClientResponse;
import org.springframework.web.reactive.function.client.WebClient;
import reactor.core.publisher.Mono;
import java.util.Collections;
import java.util.concurrent.atomic.AtomicReference;
import static org.junit.jupiter.api.Assertions.*;

class AgentIdentityProxyTest {
    private JwtAuthenticationToken principal(){
        return new JwtAuthenticationToken(Jwt.withTokenValue("verified-jwt").header("alg","HS256").claim("sub","operator").build());
    }
    @Test void forwardsVerifiedActorAndStableRequestKey(){
        AtomicReference<ClientRequest> sent=new AtomicReference<>();
        WebClient upstream=WebClient.builder().baseUrl("http://agent.test").exchangeFunction(request->{
            sent.set(request);return Mono.just(ClientResponse.create(HttpStatus.ACCEPTED).body("{}").build());}).build();
        assertEquals(202,new AgentProxyController(upstream).createRun(Collections.singletonMap("query","fixture"),"Retry-A",principal()).block().getStatusCodeValue());
        assertEquals("operator",sent.get().headers().getFirst("X-Actor-Id"));
        assertEquals("Retry-A",sent.get().headers().getFirst("Idempotency-Key"));
    }
    @Test void rejectsMalformedKeyBeforeCallingUpstream(){
        WebClient upstream=WebClient.builder().exchangeFunction(request->{fail("Invalid key reached upstream");return Mono.empty();}).build();
        GatewayException failure=assertThrows(GatewayException.class,()->new AgentProxyController(upstream)
            .createRun(Collections.singletonMap("query","fixture"),"invalid key",principal()).block());
        assertEquals("INVALID_IDEMPOTENCY_KEY",failure.getCode());
        assertEquals(400,failure.getStatus().value());
    }
}
