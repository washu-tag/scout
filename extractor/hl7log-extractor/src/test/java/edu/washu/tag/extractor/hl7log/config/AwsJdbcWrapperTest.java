package edu.washu.tag.extractor.hl7log.config;

import static org.junit.jupiter.api.Assertions.assertEquals;

import java.sql.DriverManager;
import java.sql.SQLException;
import org.junit.jupiter.api.Test;

/** The image ships the AWS JDBC Wrapper for opt-in RDS IAM auth (deploy/required-secrets.md). */
class AwsJdbcWrapperTest {

    @Test
    void awsWrapperUrl_resolvesToTheWrapperDriver() throws SQLException {
        assertEquals("software.amazon.jdbc.Driver",
                DriverManager.getDriver("jdbc:aws-wrapper:postgresql://db.example.internal:5432/ingest")
                        .getClass().getName());
    }
}
