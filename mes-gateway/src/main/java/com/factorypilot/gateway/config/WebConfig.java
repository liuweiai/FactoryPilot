package com.factorypilot.gateway.config;

import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.web.cors.CorsConfiguration;
import org.springframework.web.cors.reactive.CorsWebFilter;
import org.springframework.web.cors.reactive.UrlBasedCorsConfigurationSource;
import org.springframework.web.reactive.function.client.WebClient;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.http.client.reactive.ReactorClientHttpConnector;
import io.netty.channel.ChannelOption;
import reactor.netty.http.client.HttpClient;
import reactor.netty.resources.ConnectionProvider;
import java.time.Duration;

import java.util.Arrays;

@Configuration
public class WebConfig {
    @Bean
    public WebClient agentWebClient(AgentServiceProperties properties,ProxyProperties proxy,
            @Qualifier("jsonConnections") ConnectionProvider connections) {
        return client(properties.getBaseUrl(),proxy,connections)
                .baseUrl(properties.getBaseUrl())
                .defaultHeader("X-Gateway-Secret", properties.getSharedSecret())
                .build();
    }

    @Bean(destroyMethod="dispose")
    public ConnectionProvider jsonConnections(ProxyProperties properties){return pool("factorypilot-json",properties.getMaxConnections(),properties.getPendingAcquires());}
    @Bean(destroyMethod="dispose")
    public ConnectionProvider sseConnections(ProxyProperties properties){return pool("factorypilot-sse",properties.getSseMaxConnections(),properties.getSseMaxConnections());}
    @Bean
    public WebClient coreWebClient(CoreServiceProperties properties,ProxyProperties proxy,@Qualifier("jsonConnections") ConnectionProvider connections){return client(properties.getBaseUrl(),proxy,connections).build();}
    @Bean
    public WebClient agentSseWebClient(AgentServiceProperties properties,ProxyProperties proxy,@Qualifier("sseConnections") ConnectionProvider connections){return client(properties.getBaseUrl(),proxy,connections).defaultHeader("X-Gateway-Secret",properties.getSharedSecret()).build();}
    private static ConnectionProvider pool(String name,int maximum,int pending){
        if(maximum<1||maximum>10000||pending<1||pending>100000)throw new IllegalArgumentException("Invalid connection pool bounds");
        return ConnectionProvider.builder(name).maxConnections(maximum).pendingAcquireMaxCount(pending)
            .pendingAcquireTimeout(Duration.ofSeconds(1)).maxIdleTime(Duration.ofSeconds(30)).build();
    }
    private static WebClient.Builder client(String url,ProxyProperties proxy,ConnectionProvider connections){
        if(proxy.getMaxInMemoryBytes()<1024||proxy.getMaxInMemoryBytes()>16*1024*1024||proxy.getConnectTimeoutMs()<1)throw new IllegalArgumentException("Invalid proxy byte/connect budget");
        return WebClient.builder().baseUrl(url).codecs(codecs->codecs.defaultCodecs().maxInMemorySize(proxy.getMaxInMemoryBytes()))
            .clientConnector(new ReactorClientHttpConnector(HttpClient.create(connections).option(ChannelOption.CONNECT_TIMEOUT_MILLIS,proxy.getConnectTimeoutMs())));
    }

    @Bean
    public CorsWebFilter corsWebFilter() {
        CorsConfiguration configuration = new CorsConfiguration();
        configuration.setAllowedOrigins(Arrays.asList("http://localhost:5173", "http://localhost:3000"));
        configuration.setAllowedMethods(Arrays.asList("GET", "POST", "OPTIONS"));
        configuration.setAllowedHeaders(Arrays.asList("Content-Type", "Authorization", "Last-Event-ID", "Idempotency-Key", "X-Request-ID"));
        configuration.setExposedHeaders(Arrays.asList("X-Request-ID", "Retry-After"));
        configuration.setAllowCredentials(true);
        UrlBasedCorsConfigurationSource source = new UrlBasedCorsConfigurationSource();
        source.registerCorsConfiguration("/**", configuration);
        return new CorsWebFilter(source);
    }
}
