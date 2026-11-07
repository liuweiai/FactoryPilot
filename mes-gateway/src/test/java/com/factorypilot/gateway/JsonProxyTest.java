package com.factorypilot.gateway;

import com.factorypilot.gateway.config.ProxyProperties;
import com.factorypilot.gateway.web.GatewayException;
import com.factorypilot.gateway.web.JsonProxy;
import com.factorypilot.gateway.web.AgentProxyController;
import org.junit.jupiter.api.Test;
import org.springframework.core.io.buffer.DefaultDataBufferFactory;
import org.springframework.core.io.buffer.DataBuffer;
import org.springframework.http.HttpStatus;
import org.springframework.web.reactive.function.client.ClientResponse;
import org.springframework.web.reactive.function.client.ExchangeStrategies;
import org.springframework.web.reactive.function.client.WebClient;
import reactor.core.publisher.Flux;
import reactor.core.publisher.Mono;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.Collections;
import static org.junit.jupiter.api.Assertions.*;

class JsonProxyTest {
    @Test void finiteBudgetAcceptsLargeLegitimateBodyAndReportsExcessAs502(){
        ProxyProperties properties=new ProxyProperties();properties.setMaxInMemoryBytes(1048576);
        String large="{\"description\":\""+String.join("",Collections.nCopies(100000,"\u8bbe\u5907"))+"\"}";
        WebClient allowed=client(large,properties.getMaxInMemoryBytes());
        assertEquals(large,new JsonProxy(properties).forward(allowed.get().uri("http://upstream.test"),"test").block().getBody());
        WebClient limited=client(large,32768);
        GatewayException error=assertThrows(GatewayException.class,()->new JsonProxy(properties).forward(limited.get().uri("http://upstream.test"),"test").block());
        assertEquals(502,error.getStatus().value());assertEquals("UPSTREAM_RESPONSE_TOO_LARGE",error.getCode());
    }
    @Test void connectedButSilentUpstreamHasOverall504BudgetAndTraceHeader(){
        ProxyProperties properties=new ProxyProperties();properties.setJsonTimeoutMs(50);
        WebClient silent=WebClient.builder().exchangeFunction(request->{assertEquals("test-trace",request.headers().getFirst("X-Request-ID"));return Mono.never();}).build();
        GatewayException error=assertThrows(GatewayException.class,()->new JsonProxy(properties).forward(silent.get().uri("http://upstream.test"),"test")
            .contextWrite(context->context.put("traceId","test-trace")).block(Duration.ofSeconds(2)));
        assertEquals(504,error.getStatus().value());assertEquals("UPSTREAM_TIMEOUT",error.getCode());
    }
    @Test void programmerErrorsAreNotDisguisedAsNetwork503(){
        WebClient broken=WebClient.builder().exchangeFunction(request->Mono.error(new IllegalStateException("synthetic bug"))).build();
        assertThrows(IllegalStateException.class,()->new JsonProxy(new ProxyProperties()).forward(broken.get().uri("http://upstream.test"),"test").block());
    }
    @Test void sseUsesIndependentClientWithoutJsonOverallDeadline(){
        ProxyProperties properties=new ProxyProperties();properties.setJsonTimeoutMs(30);
        byte[] bytes="id: 59\nevent: timeline\ndata: {\"id\":59}\n\n".getBytes(StandardCharsets.UTF_8);
        WebClient stream=WebClient.builder().baseUrl("http://stream.test").exchangeFunction(request->Mono.just(ClientResponse.create(HttpStatus.OK)
            .header("Content-Type","text/event-stream").body(Flux.<DataBuffer>just(new DefaultDataBufferFactory().wrap(bytes)).delaySubscription(Duration.ofMillis(100))).build())).build();
        assertEquals("59",new AgentProxyController(stream,stream,new JsonProxy(properties)).events("run",0,null).blockFirst(Duration.ofSeconds(2)).id());
    }
    private WebClient client(String body,int budget){
        ExchangeStrategies strategies=ExchangeStrategies.builder().codecs(codecs->codecs.defaultCodecs().maxInMemorySize(budget)).build();
        byte[] bytes=body.getBytes(StandardCharsets.UTF_8);
        return WebClient.builder().exchangeStrategies(strategies).exchangeFunction(request->Mono.just(ClientResponse.create(HttpStatus.OK,strategies)
            .header("Content-Type","application/json").body(Flux.just(new DefaultDataBufferFactory().wrap(bytes))).build())).build();
    }
}
