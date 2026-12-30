package edu.washu.tag.keycloak.mappers;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.regex.Pattern;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;

/**
 * Microsoft sign-in names are email addresses; GitHub logins must pass through, or existing
 * Forgejo accounts on GitHub sites would stop matching.
 */
class ForgejoUsernameMapperTest {

    // Forgejo's IsValidUsername with dots allowed (modules/validation/helpers.go).
    private static final Pattern VALID = Pattern.compile("^[\\da-zA-Z][-.\\w]*$");
    private static final Pattern INVALID = Pattern.compile("[-._]{2,}|[-._]$");

    @ParameterizedTest
    @CsvSource({
        "octocat, octocat",
        "some-user, some-user",
        "jdoe@wustl.edu, jdoe-wustl.edu",
        "j.doe@med.wustl.edu, j.doe-med.wustl.edu",
        "jane+lab@wustl.edu, jane-lab-wustl.edu",
        "renée@wustl.edu, renee-wustl.edu",
        "o'neil@wustl.edu, oneil-wustl.edu",
        "straße@wustl.edu, strasse-wustl.edu",
    })
    void maps_to_forgejo_username(String username, String expected) {
        String mapped = ForgejoUsernameMapper.forgejoUsername(username);
        assertEquals(expected, mapped);
        assertTrue(VALID.matcher(mapped).matches() && !INVALID.matcher(mapped).find(), mapped);
    }

    @Test
    void mapping_is_stable() {
        String once = ForgejoUsernameMapper.forgejoUsername("renée@wustl.edu");
        assertEquals(once, ForgejoUsernameMapper.forgejoUsername(once));
    }

    @Test
    void registered_under_its_id() {
        assertEquals("scout-forgejo-username-mapper", new ForgejoUsernameMapper().getId());
    }
}
