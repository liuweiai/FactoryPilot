package com.factorypilot.core;

import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.security.config.annotation.web.builders.HttpSecurity;
import org.springframework.security.config.http.SessionCreationPolicy;
import org.springframework.security.oauth2.jose.jws.MacAlgorithm;
import org.springframework.security.oauth2.jwt.*;
import org.springframework.security.oauth2.server.resource.authentication.JwtAuthenticationConverter;
import org.springframework.security.oauth2.server.resource.authentication.JwtGrantedAuthoritiesConverter;
import org.springframework.security.web.SecurityFilterChain;
import org.springframework.security.web.authentication.UsernamePasswordAuthenticationFilter;
import org.springframework.web.filter.OncePerRequestFilter;
import javax.crypto.spec.SecretKeySpec;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Map;

@Configuration
public class SecurityConfig {
    @Bean JwtDecoder jwtDecoder(@Value("${factorypilot.jwt-secret}") String secret) {
        if (secret.getBytes(StandardCharsets.UTF_8).length<32) throw new IllegalArgumentException("JWT_SECRET must contain at least 32 bytes");
        var decoder=NimbusJwtDecoder.withSecretKey(new SecretKeySpec(secret.getBytes(StandardCharsets.UTF_8),"HmacSHA256"))
            .macAlgorithm(MacAlgorithm.HS256).build();
        decoder.setJwtValidator(JwtValidators.createDefaultWithIssuer("factorypilot-gateway"));
        return decoder;
    }
    @Bean SecurityFilterChain security(HttpSecurity http,@Value("${factorypilot.core-secret}") String secret,ObjectMapper mapper) throws Exception {
        var granted=new JwtGrantedAuthoritiesConverter();granted.setAuthoritiesClaimName("roles");granted.setAuthorityPrefix("ROLE_");
        var converter=new JwtAuthenticationConverter();converter.setJwtGrantedAuthoritiesConverter(granted);
        return http.csrf(c->c.disable()).sessionManagement(c->c.sessionCreationPolicy(SessionCreationPolicy.STATELESS))
            .authorizeHttpRequests(c->c.requestMatchers("/actuator/health","/internal/**").permitAll()
                .requestMatchers("/api/work-orders/*/demo-inspections").hasAnyRole("SUPERVISOR","ADMIN")
                .requestMatchers("/api/outbox/**").hasAnyRole("SUPERVISOR","ADMIN")
                .anyRequest().authenticated())
            .exceptionHandling(c->c.authenticationEntryPoint((req,res,e)->writeError(mapper,res,401,"UNAUTHORIZED","Authentication required"))
                .accessDeniedHandler((req,res,e)->writeError(mapper,res,403,"FORBIDDEN","Insufficient permission")))
            .oauth2ResourceServer(c->c.jwt(j->j.jwtAuthenticationConverter(converter)))
            .addFilterBefore(new OncePerRequestFilter() {
                @Override protected void doFilterInternal(HttpServletRequest req,HttpServletResponse res,FilterChain chain) throws ServletException,IOException {
                    if(req.getRequestURI().startsWith("/internal/")) {
                        String supplied=req.getHeader("X-Core-Secret");
                        if(secret.length()<24 || supplied==null || !MessageDigest.isEqual(secret.getBytes(StandardCharsets.UTF_8),supplied.getBytes(StandardCharsets.UTF_8))) {
                            writeError(mapper,res,401,"UNAUTHORIZED","Trusted service authentication required");return;
                        }
                    }
                    chain.doFilter(req,res);
                }
            },UsernamePasswordAuthenticationFilter.class).build();
    }
    private static void writeError(ObjectMapper mapper,HttpServletResponse res,int status,String code,String message) throws IOException {
        res.setStatus(status);res.setContentType("application/json");mapper.writeValue(res.getOutputStream(),Map.of("code",code,"message",message));
    }
}
