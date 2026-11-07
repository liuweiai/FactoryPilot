package com.factorypilot.gateway.security;

import com.factorypilot.gateway.config.AuthProperties;
import com.factorypilot.gateway.web.GatewayException;
import org.springframework.beans.factory.DisposableBean;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import reactor.core.publisher.Mono;
import reactor.core.scheduler.Scheduler;
import reactor.core.scheduler.Schedulers;
import java.nio.charset.StandardCharsets;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicInteger;

/** CPU work stays off Netty; both waiting work and per-peer admission state are bounded. */
@Service
public class AuthAdmissionService implements DisposableBean {
    private final DemoIdentityService identities;
    private final AuthProperties properties;
    private final ThreadPoolExecutor executor;
    private final Scheduler scheduler;
    private final LinkedHashMap<String,Bucket> buckets=new LinkedHashMap<>(16,.75f,true);
    private static final class Bucket { double tokens;long touched;Bucket(double t,long now){tokens=t;touched=now;} }
    public AuthAdmissionService(DemoIdentityService identities,AuthProperties properties){
        if(properties.getWorkers()<1||properties.getWorkers()>64||properties.getQueueCapacity()<1||properties.getQueueCapacity()>10000
            ||properties.getRateLimitCapacity()<1||properties.getRateWindowSeconds()<1||properties.getRateMaxEntries()<1
            ||properties.getRateEntryTtlSeconds()<properties.getRateWindowSeconds())throw new IllegalArgumentException("Invalid authentication capacity configuration");
        this.identities=identities;this.properties=properties;
        AtomicInteger sequence=new AtomicInteger();
        executor=new ThreadPoolExecutor(properties.getWorkers(),properties.getWorkers(),0,TimeUnit.MILLISECONDS,
            new ArrayBlockingQueue<>(properties.getQueueCapacity()),task->{Thread thread=new Thread(task,"factorypilot-auth-"+sequence.incrementAndGet());thread.setDaemon(true);return thread;},new ThreadPoolExecutor.AbortPolicy());
        scheduler=Schedulers.fromExecutorService(executor,"factorypilot-auth");
    }
    public Mono<DemoIdentityService.UserIdentity> authenticate(String username,String password,String peer){
        return Mono.defer(()->{
            if(password==null||password.getBytes(StandardCharsets.UTF_8).length>72)
                return Mono.error(new GatewayException(HttpStatus.BAD_REQUEST,"VALIDATION_ERROR","Password must contain at most 72 UTF-8 bytes"));
            if(!admit(peer,System.nanoTime()))return Mono.error(new GatewayException(HttpStatus.TOO_MANY_REQUESTS,"AUTH_RATE_LIMITED","Too many login attempts; retry later"));
            return Mono.fromCallable(()->identities.authenticate(username,password)).subscribeOn(scheduler)
                .flatMap(Mono::justOrEmpty);
        }).onErrorMap(error->isRejected(error)?new GatewayException(HttpStatus.SERVICE_UNAVAILABLE,"AUTH_BUSY","Authentication capacity is full; retry later"):error);
    }
    private boolean isRejected(Throwable error){for(Throwable t=error;t!=null;t=t.getCause())if(t instanceof RejectedExecutionException)return true;return false;}
    private synchronized boolean admit(String peer,long now){
        long ttl=TimeUnit.SECONDS.toNanos(properties.getRateEntryTtlSeconds());
        Iterator<Map.Entry<String,Bucket>> iterator=buckets.entrySet().iterator();
        while(iterator.hasNext()){Map.Entry<String,Bucket> entry=iterator.next();if(now-entry.getValue().touched>=ttl)iterator.remove();else break;}
        Bucket bucket=buckets.get(peer);
        if(bucket==null){if(buckets.size()>=properties.getRateMaxEntries())return false;bucket=new Bucket(properties.getRateLimitCapacity(),now);buckets.put(peer,bucket);}
        bucket.tokens=Math.min(properties.getRateLimitCapacity(),bucket.tokens+(now-bucket.touched)/(double)TimeUnit.SECONDS.toNanos(properties.getRateWindowSeconds())*properties.getRateLimitCapacity());
        bucket.touched=now;
        if(bucket.tokens<1)return false;bucket.tokens-=1;return true;
    }
    public int activeCount(){return executor.getActiveCount();}
    public int queuedCount(){return executor.getQueue().size();}
    public synchronized int trackedPeers(){return buckets.size();}
    @Override public void destroy(){executor.shutdown();try{if(!executor.awaitTermination(5,TimeUnit.SECONDS))executor.shutdownNow();}catch(InterruptedException e){executor.shutdownNow();Thread.currentThread().interrupt();}finally{scheduler.dispose();}}
}
