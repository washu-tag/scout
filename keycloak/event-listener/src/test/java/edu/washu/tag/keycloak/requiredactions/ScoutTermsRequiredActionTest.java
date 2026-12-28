package edu.washu.tag.keycloak.requiredactions;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

/**
 * The provider's own label names no platform; the realm import gives the action its
 * site's or platform's name.
 */
class ScoutTermsRequiredActionTest {

    @Test
    void displayText_names_no_platform() {
        assertEquals("Accept Terms of Use", new ScoutTermsRequiredAction().getDisplayText());
    }
}
