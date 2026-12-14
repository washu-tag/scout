package edu.washu.tag.extractor.hl7log.config;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.sql.DriverManager;
import java.sql.SQLException;
import org.junit.jupiter.api.Test;
import software.amazon.awssdk.auth.credentials.AwsBasicCredentials;
import software.amazon.awssdk.auth.credentials.StaticCredentialsProvider;
import software.amazon.awssdk.regions.Region;
import software.amazon.jdbc.plugin.iam.LightRdsUtility;

/** The image ships the AWS JDBC Wrapper for opt-in RDS IAM auth (deploy/required-secrets.md). */
class AwsJdbcWrapperTest {

    @Test
    void awsWrapperUrl_resolvesToTheWrapperDriver() throws SQLException {
        assertEquals("software.amazon.jdbc.Driver",
                DriverManager.getDriver("jdbc:aws-wrapper:postgresql://db.example.internal:5432/ingest")
                        .getClass().getName());
    }

    // The wrapper's SDK dependencies are optional: its iam plugin signs with the modules s3 and sts bring.
    @Test
    void iamPlugin_signsTokensWithTheShippedSdk() {
        String token = new LightRdsUtility().generateAuthenticationToken(
                StaticCredentialsProvider.create(AwsBasicCredentials.create("AKIDEXAMPLE", "test-secret")),
                Region.US_EAST_2, "db.example.internal", 5432, "ingest_iam");
        assertTrue(token.startsWith("db.example.internal:5432/?"), token);
        assertTrue(token.contains("Action=connect") && token.contains("DBUser=ingest_iam")
                && token.contains("X-Amz-Signature="), token);
    }
}
