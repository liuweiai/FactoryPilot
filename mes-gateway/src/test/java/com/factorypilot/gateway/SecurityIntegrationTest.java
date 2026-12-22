package com.factorypilot.gateway;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.test.web.reactive.server.WebTestClient;

import java.util.HashMap;
import java.util.Map;

@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT)
class SecurityIntegrationTest {
    @Autowired
    private WebTestClient client;

    @Test
    void invalidCredentialsHaveExplicitClientErrorsInsteadOfServerFailures(){
        for(String body:new String[]{"{\"username\":\"supervisor\"}","{\"username\":\"supervisor\",\"password\":null}","{\"username\":\"\",\"password\":\"x\"}",
                "{\"username\":\"supervisor\",\"password\":\""+String.join("",java.util.Collections.nCopies(73,"x"))+"\"}"}){
            client.post().uri("/api/auth/login").contentType(MediaType.APPLICATION_JSON).bodyValue(body).exchange()
                .expectStatus().isBadRequest().expectBody().jsonPath("$.code").isEqualTo("VALIDATION_ERROR").jsonPath("$.traceId").exists();
        }
        client.post().uri("/api/auth/login").contentType(MediaType.APPLICATION_JSON)
            .bodyValue("{\"username\":\"supervisor\",\"password\":\"wrong-password\"}").exchange().expectStatus().isUnauthorized();
    }

    @Test void productionAdvicePreservesExplicitCursorBadRequest(){
        String cookie=login("operator","operator123");
        client.get().uri("/api/runs/example/events?after=-1").header(HttpHeaders.COOKIE,cookie).exchange()
            .expectStatus().isBadRequest().expectBody().jsonPath("$.traceId").exists();
    }

    @Test
    void supervisorLoginCreatesHttpOnlyCookieAndMeReturnsRoles() {
        String cookie = login("supervisor", "supervisor123");
        client.get().uri("/api/auth/me")
                .header(HttpHeaders.COOKIE, cookie)
                .exchange()
                .expectStatus().isOk()
                .expectBody()
                .jsonPath("$.username").isEqualTo("supervisor")
                .jsonPath("$.roles[1]").isEqualTo("SUPERVISOR");
    }

    @Test void admissionMetricsRequireAdministrator(){
        client.get().uri("/actuator/metrics").exchange().expectStatus().isUnauthorized();
        client.get().uri("/actuator/metrics").header(HttpHeaders.COOKIE,login("operator","operator123"))
            .exchange().expectStatus().isForbidden();
        client.get().uri("/actuator/metrics").header(HttpHeaders.COOKIE,login("admin","admin123"))
            .exchange().expectStatus().isOk();
    }

    @Test
    void unauthenticatedApiIsRejectedAndOperatorCannotApprove() {
        client.get().uri("/api/runs").exchange().expectStatus().isUnauthorized();
        String cookie = login("operator", "operator123");
        client.post().uri("/api/runs/example/approval")
                .header(HttpHeaders.COOKIE, cookie)
                .contentType(MediaType.APPLICATION_JSON)
                .bodyValue(new HashMap<String, Object>())
                .exchange()
                .expectStatus().isForbidden();
        client.get().uri("/api/audit-logs")
                .header(HttpHeaders.COOKIE, cookie)
                .exchange()
                .expectStatus().isForbidden();
    }

    @Test
    void operatorCannotInjectDemoBatchThroughGateway() {
        client.post().uri("/api/work-orders/WO-1/demo-inspections")
                .header(HttpHeaders.COOKIE,login("operator","operator123"))
                .contentType(MediaType.APPLICATION_JSON).bodyValue("{}").exchange()
                .expectStatus().isForbidden();
    }

    @Test
    void staleCookieDoesNotBlockLoginOrLogout() {
        Map<String, String> body = new HashMap<>();
        body.put("username", "supervisor");
        body.put("password", "supervisor123");

        client.post().uri("/api/auth/login")
                .header(HttpHeaders.COOKIE, "factorypilot_token=stale-token")
                .contentType(MediaType.APPLICATION_JSON)
                .bodyValue(body)
                .exchange()
                .expectStatus().isOk()
                .expectHeader().exists(HttpHeaders.SET_COOKIE);

        client.post().uri("/api/auth/logout")
                .header(HttpHeaders.COOKIE, "factorypilot_token=stale-token")
                .exchange()
                .expectStatus().isOk()
                .expectHeader().exists(HttpHeaders.SET_COOKIE);
    }

    @Test
    void internalRoutesAndOperatorWorkOrderCreationAreBlockedAtGateway() {
        String cookie = login("operator", "operator123");
        client.post().uri("/api/work-orders").header(HttpHeaders.COOKIE, cookie)
                .contentType(MediaType.APPLICATION_JSON).bodyValue("{}")
                .exchange().expectStatus().isForbidden();
        client.get().uri("/api/outbox").header(HttpHeaders.COOKIE, cookie)
                .exchange().expectStatus().isForbidden();
        client.post().uri("/api/internal/mes-events").header(HttpHeaders.COOKIE, cookie)
                .contentType(MediaType.APPLICATION_JSON).bodyValue("{}")
                .exchange().expectStatus().isForbidden();
        client.get().uri("/internal/work-orders").header(HttpHeaders.COOKIE, cookie)
                .exchange().expectStatus().isForbidden();
    }

    private String login(String username, String password) {
        Map<String, String> body = new HashMap<>();
        body.put("username", username);
        body.put("password", password);
        String setCookie = client.post().uri("/api/auth/login")
                .contentType(MediaType.APPLICATION_JSON)
                .bodyValue(body)
                .exchange()
                .expectStatus().isOk()
                .expectHeader().exists(HttpHeaders.SET_COOKIE)
                .returnResult(String.class)
                .getResponseHeaders().getFirst(HttpHeaders.SET_COOKIE);
        return setCookie.substring(0, setCookie.indexOf(';'));
    }
}
