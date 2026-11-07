package com.factorypilot.gateway.config;

import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.stereotype.Component;
import org.springframework.validation.annotation.Validated;
import javax.validation.constraints.Min;
import javax.validation.constraints.Max;

@Component
@Validated
@ConfigurationProperties(prefix="factorypilot.agent-admission")
public class AgentAdmissionProperties {
    private boolean enabled;
    @Min(1) @Max(10000) private int requests=30;
    @Min(1) @Max(3600) private int windowSeconds=60;
    @Min(50) @Max(5000) private int timeoutMs=500;
    public boolean isEnabled(){return enabled;}
    public void setEnabled(boolean value){enabled=value;}
    public int getRequests(){return requests;}
    public void setRequests(int value){requests=value;}
    public int getWindowSeconds(){return windowSeconds;}
    public void setWindowSeconds(int value){windowSeconds=value;}
    public int getTimeoutMs(){return timeoutMs;}
    public void setTimeoutMs(int value){timeoutMs=value;}
}
