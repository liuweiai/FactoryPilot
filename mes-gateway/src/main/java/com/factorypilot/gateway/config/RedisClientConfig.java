package com.factorypilot.gateway.config;

import io.lettuce.core.ClientOptions;
import io.lettuce.core.SocketOptions;
import org.springframework.boot.autoconfigure.data.redis.LettuceClientConfigurationBuilderCustomizer;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import java.time.Duration;

@Configuration
public class RedisClientConfig {
    @Bean
    LettuceClientConfigurationBuilderCustomizer boundedRedisCommands(){
        return builder->builder.clientOptions(ClientOptions.builder().autoReconnect(true)
            .requestQueueSize(128)
            .disconnectedBehavior(ClientOptions.DisconnectedBehavior.REJECT_COMMANDS)
            .socketOptions(SocketOptions.builder().connectTimeout(Duration.ofMillis(500)).build())
            .build());
    }
}
