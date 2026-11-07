package com.factorypilot.gateway.config;

import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.context.annotation.Configuration;

@Configuration
@ConfigurationProperties(prefix="factorypilot.auth")
public class AuthProperties {
    private int workers=Math.max(1,Math.min(4,Runtime.getRuntime().availableProcessors()));
    private int queueCapacity=32;
    private int rateLimitCapacity=60;
    private int rateWindowSeconds=60;
    private int rateMaxEntries=2048;
    private int rateEntryTtlSeconds=120;
    public int getWorkers(){return workers;} public void setWorkers(int v){workers=v;}
    public int getQueueCapacity(){return queueCapacity;} public void setQueueCapacity(int v){queueCapacity=v;}
    public int getRateLimitCapacity(){return rateLimitCapacity;} public void setRateLimitCapacity(int v){rateLimitCapacity=v;}
    public int getRateWindowSeconds(){return rateWindowSeconds;} public void setRateWindowSeconds(int v){rateWindowSeconds=v;}
    public int getRateMaxEntries(){return rateMaxEntries;} public void setRateMaxEntries(int v){rateMaxEntries=v;}
    public int getRateEntryTtlSeconds(){return rateEntryTtlSeconds;} public void setRateEntryTtlSeconds(int v){rateEntryTtlSeconds=v;}
}
