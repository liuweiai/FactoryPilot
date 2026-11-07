package com.factorypilot.gateway.web;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.springframework.web.server.ServerWebExchange;
import org.springframework.web.server.ServerWebInputException;
import org.springframework.web.server.ResponseStatusException;
import java.util.LinkedHashMap;
import java.util.Map;

@RestControllerAdvice
public class GatewayErrors {
    private static final Logger log=LoggerFactory.getLogger(GatewayErrors.class);
    @ExceptionHandler(GatewayException.class)
    public ResponseEntity<Map<String,Object>> gateway(GatewayException e,ServerWebExchange exchange){
        ResponseEntity.BodyBuilder response=ResponseEntity.status(e.getStatus());
        if(e.getCode().startsWith("AUTH_") || e.getCode().startsWith("AGENT_"))response.header("Retry-After","5");
        return response.body(body(e.getCode(),e.getMessage(),exchange));
    }
    @ExceptionHandler(ServerWebInputException.class)
    public ResponseEntity<Map<String,Object>> invalid(ServerWebInputException e,ServerWebExchange exchange){return ResponseEntity.badRequest().body(body("VALIDATION_ERROR","Invalid request fields",exchange));}
    @ExceptionHandler(ResponseStatusException.class)
    public ResponseEntity<Map<String,Object>> status(ResponseStatusException e,ServerWebExchange exchange){return ResponseEntity.status(e.getStatus()).body(body("REQUEST_REJECTED",e.getReason()==null?"Request rejected":e.getReason(),exchange));}
    @ExceptionHandler(Exception.class)
    public ResponseEntity<Map<String,Object>> unexpected(Exception e,ServerWebExchange exchange){
        log.error("event=gateway_unexpected_failure traceId={} exception={}",exchange.getAttribute("traceId"),e.getClass().getSimpleName(),e);
        return ResponseEntity.status(500).body(body("INTERNAL_ERROR","Unexpected gateway failure",exchange));
    }
    private Map<String,Object> body(String code,String message,ServerWebExchange exchange){Map<String,Object> result=new LinkedHashMap<>();result.put("code",code);result.put("message",message);result.put("traceId",exchange.getAttributeOrDefault("traceId","unknown"));return result;}
}
