package com.factorypilot.gateway;

import com.factorypilot.gateway.config.AuthProperties;
import com.factorypilot.gateway.security.AuthAdmissionService;
import com.factorypilot.gateway.security.DemoIdentityService;
import com.factorypilot.gateway.web.GatewayException;
import org.junit.jupiter.api.Test;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.ReactiveSecurityContextHolder;
import reactor.core.Disposable;
import java.time.Duration;
import java.util.Collections;
import java.util.Optional;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;
import static org.mockito.ArgumentMatchers.*;

class AuthAdmissionTest {
    private DemoIdentityService.UserIdentity user(){return new DemoIdentityService.UserIdentity("operator","hash","Operator",Collections.singletonList("OPERATOR"));}
    private AuthProperties properties(){AuthProperties p=new AuthProperties();p.setWorkers(1);p.setQueueCapacity(1);p.setRateLimitCapacity(100);return p;}
    @Test void passwordWorkIsDeferredOffSubscriberAndReactorSecurityContextSurvives(){
        DemoIdentityService identities=mock(DemoIdentityService.class);AtomicReference<String> worker=new AtomicReference<>();
        when(identities.authenticate(anyString(),anyString())).thenAnswer(invocation->{worker.set(Thread.currentThread().getName());return Optional.of(user());});
        AuthAdmissionService service=new AuthAdmissionService(identities,properties());
        try{
            reactor.core.publisher.Mono<DemoIdentityService.UserIdentity> pending=service.authenticate("operator","password","peer");verifyNoInteractions(identities);
            String context=pending.flatMap(identity->ReactiveSecurityContextHolder.getContext().map(security->security.getAuthentication().getName()))
                .contextWrite(ReactiveSecurityContextHolder.withAuthentication(new UsernamePasswordAuthenticationToken("context-user","ignored"))).block(Duration.ofSeconds(2));
            assertEquals("context-user",context);assertTrue(worker.get().startsWith("factorypilot-auth-"));
        }finally{service.destroy();}
    }
    @Test void oneWorkerAndOneQueueRejectThirdRequestWithoutCallerRuns() throws Exception{
        DemoIdentityService identities=mock(DemoIdentityService.class);CountDownLatch started=new CountDownLatch(1),release=new CountDownLatch(1);
        when(identities.authenticate(anyString(),anyString())).thenAnswer(invocation->{assertTrue(Thread.currentThread().getName().startsWith("factorypilot-auth-"));started.countDown();release.await(3,TimeUnit.SECONDS);return Optional.of(user());});
        AuthAdmissionService service=new AuthAdmissionService(identities,properties());Disposable first=null,second=null;
        try{
            first=service.authenticate("operator","password","peer").subscribe();assertTrue(started.await(2,TimeUnit.SECONDS));
            second=service.authenticate("operator","password","peer").subscribe();assertEquals(1,service.activeCount());assertEquals(1,service.queuedCount());
            GatewayException error=assertThrows(GatewayException.class,()->service.authenticate("operator","password","peer").block(Duration.ofSeconds(2)));
            assertEquals("AUTH_BUSY",error.getCode());assertEquals(1,service.activeCount());assertEquals(1,service.queuedCount());
        }finally{release.countDown();if(first!=null)first.dispose();if(second!=null)second.dispose();service.destroy();}
    }
    @Test void admissionStateAndAttemptCountsAreBounded(){
        DemoIdentityService identities=mock(DemoIdentityService.class);when(identities.authenticate(anyString(),anyString())).thenReturn(Optional.of(user()));
        AuthProperties p=properties();p.setRateLimitCapacity(1);p.setRateMaxEntries(2);
        AuthAdmissionService service=new AuthAdmissionService(identities,p);
        try{
            service.authenticate("operator","password","peer-1").block();
            assertEquals("AUTH_RATE_LIMITED",assertThrows(GatewayException.class,()->service.authenticate("operator","password","peer-1").block()).getCode());
            service.authenticate("operator","password","peer-2").block();
            assertEquals("AUTH_RATE_LIMITED",assertThrows(GatewayException.class,()->service.authenticate("operator","password","peer-3").block()).getCode());
            assertEquals(2,service.trackedPeers());verify(identities,times(2)).authenticate(anyString(),anyString());
        }finally{service.destroy();}
    }
}
