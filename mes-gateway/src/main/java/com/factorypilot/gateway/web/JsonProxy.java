package com.factorypilot.gateway.web;

import com.factorypilot.gateway.config.ProxyProperties;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.core.io.buffer.DataBufferLimitException;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.stereotype.Component;
import org.springframework.web.reactive.function.client.WebClient;
import org.springframework.web.reactive.function.client.WebClientRequestException;
import reactor.core.publisher.Mono;
import java.io.IOException;
import java.time.Duration;
import java.util.concurrent.TimeoutException;

@Component
public class JsonProxy {
    private static final Logger log=LoggerFactory.getLogger(JsonProxy.class);
    private final ProxyProperties properties;
    public JsonProxy(ProxyProperties properties){if(properties.getJsonTimeoutMs()<1)throw new IllegalArgumentException("JSON timeout must be positive");this.properties=properties;}
    public Mono<ResponseEntity<String>> forward(WebClient.RequestHeadersSpec<?> request,String upstream){
        return Mono.deferContextual(context->request.headers(headers->{String traceId=context.getOrDefault("traceId","unknown");headers.set("X-Request-ID",traceId);headers.set("X-Trace-Id",traceId);})
            .exchangeToMono(response->response.bodyToMono(String.class).defaultIfEmpty("")
                .map(body->ResponseEntity.status(response.statusCode()).contentType(MediaType.APPLICATION_JSON).body(body)))
            .timeout(Duration.ofMillis(properties.getJsonTimeoutMs()))
            .onErrorMap(error->{
                GatewayException failure=classify(error);
                if(failure==null)return error;
                log.warn("event=gateway_upstream_failure traceId={} upstream={} code={} exception={}",context.getOrDefault("traceId","unknown"),upstream,failure.getCode(),error.getClass().getSimpleName());
                return failure;
            }));
    }
    private GatewayException classify(Throwable error){
        for(Throwable t=error;t!=null;t=t.getCause()){
            if(t instanceof DataBufferLimitException)return new GatewayException(HttpStatus.BAD_GATEWAY,"UPSTREAM_RESPONSE_TOO_LARGE","Upstream response exceeds the configured byte budget");
        }
        for(Throwable t=error;t!=null;t=t.getCause()){
            if(t instanceof TimeoutException||t.getClass().getSimpleName().equals("ReadTimeoutException"))return new GatewayException(HttpStatus.GATEWAY_TIMEOUT,"UPSTREAM_TIMEOUT","Upstream request deadline exceeded; retry the same request");
        }
        for(Throwable t=error;t!=null;t=t.getCause()){
            if(t instanceof WebClientRequestException||t instanceof IOException||t.getClass().getSimpleName().startsWith("PoolAcquire"))return new GatewayException(HttpStatus.SERVICE_UNAVAILABLE,"UPSTREAM_UNAVAILABLE","Upstream connection is unavailable; retry the same request");
        }
        return null;
    }
}
