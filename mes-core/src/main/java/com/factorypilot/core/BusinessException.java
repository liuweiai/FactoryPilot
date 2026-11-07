package com.factorypilot.core;

import org.springframework.http.HttpStatus;

public class BusinessException extends RuntimeException {
    final HttpStatus status;
    final String code;
    public BusinessException(HttpStatus status,String code,String message) { super(message);this.status=status;this.code=code; }
    public static BusinessException conflict(String message) { return new BusinessException(HttpStatus.CONFLICT,"CONFLICT",message); }
    public static BusinessException forbidden(String message) { return new BusinessException(HttpStatus.FORBIDDEN,"FORBIDDEN",message); }
}
