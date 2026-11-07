package com.factorypilot.gateway.config;

import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.context.annotation.Configuration;

@Configuration @ConfigurationProperties(prefix="factorypilot.proxy")
public class ProxyProperties {
    private int maxInMemoryBytes=1048576;
    private long jsonTimeoutMs=10000;
    private int connectTimeoutMs=3000;
    private int maxConnections=64;
    private int pendingAcquires=128;
    private int sseMaxConnections=32;
    public int getMaxInMemoryBytes(){return maxInMemoryBytes;} public void setMaxInMemoryBytes(int v){maxInMemoryBytes=v;}
    public long getJsonTimeoutMs(){return jsonTimeoutMs;} public void setJsonTimeoutMs(long v){jsonTimeoutMs=v;}
    public int getConnectTimeoutMs(){return connectTimeoutMs;} public void setConnectTimeoutMs(int v){connectTimeoutMs=v;}
    public int getMaxConnections(){return maxConnections;} public void setMaxConnections(int v){maxConnections=v;}
    public int getPendingAcquires(){return pendingAcquires;} public void setPendingAcquires(int v){pendingAcquires=v;}
    public int getSseMaxConnections(){return sseMaxConnections;} public void setSseMaxConnections(int v){sseMaxConnections=v;}
}
