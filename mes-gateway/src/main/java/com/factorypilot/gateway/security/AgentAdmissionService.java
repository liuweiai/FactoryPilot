package com.factorypilot.gateway.security;

import com.factorypilot.gateway.config.AgentAdmissionProperties;
import com.factorypilot.gateway.web.GatewayException;
import io.micrometer.core.instrument.MeterRegistry;
import org.springframework.data.redis.core.ReactiveStringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import reactor.core.publisher.Mono;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.time.Duration;
import java.util.Arrays;
import java.util.Collections;

/** Shared fixed-window admission; SQL separately owns unfinished-task capacity. */
@Service
public class AgentAdmissionService {
    private static final DefaultRedisScript<Long> SCRIPT=new DefaultRedisScript<>(
        "local n=tonumber(redis.call('GET',KEYS[1]) or '0'); " +
        "if n>=tonumber(ARGV[1]) then return 0 end; " +
        "n=redis.call('INCR',KEYS[1]); if n==1 then redis.call('PEXPIRE',KEYS[1],ARGV[2]) end; return 1", Long.class);
    private final ReactiveStringRedisTemplate redis;
    private final AgentAdmissionProperties properties;
    private final MeterRegistry metrics;
    public AgentAdmissionService(ReactiveStringRedisTemplate redis,AgentAdmissionProperties properties,MeterRegistry metrics){
        this.redis=redis;this.properties=properties;this.metrics=metrics;
    }
    public Mono<Void> admit(String actor){
        if(!properties.isEnabled())return Mono.empty();
        return Mono.defer(()->redis.execute(SCRIPT,Collections.singletonList(rateKey(actor)),
                Arrays.asList(Integer.toString(properties.getRequests()),Long.toString(properties.getWindowSeconds()*1000L)))
            .next().switchIfEmpty(Mono.error(new IllegalStateException("Missing Redis admission result")))
            .timeout(Duration.ofMillis(properties.getTimeoutMs()))
            .onErrorMap(error->new GatewayException(HttpStatus.SERVICE_UNAVAILABLE,"AGENT_ADMISSION_UNAVAILABLE",
                    "Task admission is temporarily unavailable"))
            .flatMap(allowed->{
                if(allowed==1){metrics.counter("agent.admission.requests","outcome","allowed").increment();return Mono.<Void>empty();}
                metrics.counter("agent.admission.requests","outcome","rate_limited").increment();
                return Mono.error(new GatewayException(HttpStatus.TOO_MANY_REQUESTS,"AGENT_RATE_LIMITED","Too many diagnosis requests; retry later"));
            }).doOnError(error->{if(error instanceof GatewayException && ((GatewayException)error).getStatus()==HttpStatus.SERVICE_UNAVAILABLE)
                metrics.counter("agent.admission.requests","outcome","redis_error").increment();}));
    }
    public static String rateKey(String actor){
        try{
            byte[] digest=MessageDigest.getInstance("SHA-256").digest(actor.getBytes(StandardCharsets.UTF_8));
            StringBuilder hex=new StringBuilder();for(byte value:digest)hex.append(String.format("%02x",value&255));
            return "factorypilot:admission:rate:"+hex;
        }catch(NoSuchAlgorithmException error){throw new IllegalStateException(error);}
    }
}
