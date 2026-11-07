package com.factorypilot.core;

import org.flywaydb.core.Flyway;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import java.util.UUID;
import static org.assertj.core.api.Assertions.*;

class CoreMigrationTest {
    @Test void v2PreservesExistingV1IdempotencyRecordsAndAddsDispatchIndexes() {
        String url = "jdbc:h2:mem:migration-" + UUID.randomUUID() + ";MODE=MySQL;DB_CLOSE_DELAY=-1";
        Flyway.configure().dataSource(url, "sa", "")
                .locations("classpath:db/migration", "classpath:db/vendor/h2")
                .target("1").load().migrate();
        JdbcTemplate jdbc = new JdbcTemplate(new DriverManagerDataSource(url, "sa", ""));
        jdbc.update("INSERT INTO mes_idempotency(scope,request_key,fingerprint,response_json,created_at) VALUES(?,?,?,?,?)",
                "create:supervisor", "old-key", "fingerprint", "{\"id\":\"preserved\"}", 1000L);
        Flyway.configure().dataSource(url, "sa", "")
                .locations("classpath:db/migration", "classpath:db/vendor/h2")
                .load().migrate();
        assertThat(jdbc.queryForObject("SELECT response_json FROM mes_idempotency WHERE request_key='old-key'", String.class))
                .isEqualTo("{\"id\":\"preserved\"}");
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM INFORMATION_SCHEMA.INDEXES WHERE INDEX_NAME='IX_MES_OUTBOX_EXPIRED_LEASE'", Integer.class))
                .isEqualTo(1);
    }
}
