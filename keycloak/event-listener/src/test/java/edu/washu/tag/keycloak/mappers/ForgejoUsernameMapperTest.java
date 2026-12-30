package edu.washu.tag.keycloak.mappers;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import java.util.Map;
import java.util.Set;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;
import org.keycloak.models.AuthenticatedClientSessionModel;
import org.keycloak.models.ClientModel;
import org.keycloak.models.ClientSessionContext;
import org.keycloak.models.KeycloakSession;
import org.keycloak.models.ProtocolMapperModel;
import org.keycloak.models.RealmModel;
import org.keycloak.models.UserModel;
import org.keycloak.models.UserProvider;
import org.keycloak.models.UserSessionModel;
import org.keycloak.representations.IDToken;

/**
 * Microsoft sign-in names are email addresses; GitHub logins must pass through, or existing
 * Forgejo accounts on GitHub sites would stop matching. Forgejo takes the claim as the
 * account name, so no two users may get the same one.
 */
class ForgejoUsernameMapperTest {

    private static final Set<String> RESERVED = Set.of("forgejo-admin");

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
        assertTrue(ForgejoUsernameMapper.usable(mapped, RESERVED), mapped);
    }

    @Test
    void mapping_is_stable() {
        String once = ForgejoUsernameMapper.forgejoUsername("renée@wustl.edu");
        assertEquals(once, ForgejoUsernameMapper.forgejoUsername(once));
    }

    @ParameterizedTest
    @ValueSource(strings = {
        "forgejo-admin",
        "Forgejo-Admin",
        "a-very-long-name-that-forgejo-will-not-take",
        "jane--doe",
        "trailing.",
        "-leading",
        "has/slash",
    })
    void refuses_reserved_and_invalid_names(String name) {
        assertFalse(ForgejoUsernameMapper.usable(name, RESERVED), name);
    }

    @Test
    void saves_a_free_name() {
        UserModel user = user("jdoe@wustl.edu", null);
        assertEquals("jdoe-wustl.edu", ForgejoUsernameMapper.claimUsername(user, RESERVED, name -> false));
        verify(user).setSingleAttribute(ForgejoUsernameMapper.ATTRIBUTE, "jdoe-wustl.edu");
    }

    @Test
    void refuses_a_name_another_user_has() {
        UserModel user = user("a@b-x.com", null);
        assertNull(ForgejoUsernameMapper.claimUsername(user, RESERVED, "a-b-x.com"::equals));
        verify(user, never()).setSingleAttribute(anyString(), anyString());
    }

    @Test
    void refuses_a_name_that_maps_to_the_admin() {
        UserModel user = user("forgejo@admin", null);
        assertNull(ForgejoUsernameMapper.claimUsername(user, RESERVED, name -> false));
        verify(user, never()).setSingleAttribute(anyString(), anyString());
    }

    @Test
    void keeps_a_saved_name_when_the_username_changes() {
        UserModel user = user("jdoe@new.wustl.edu", "jdoe-wustl.edu");
        assertEquals("jdoe-wustl.edu", ForgejoUsernameMapper.claimUsername(user, RESERVED, name -> true));
        verify(user, never()).setSingleAttribute(anyString(), anyString());
    }

    @Test
    void claims_for_a_listed_client() {
        IDToken token = new IDToken();
        mapFor("jupyterhub", user("jdoe@wustl.edu", null), token);
        assertEquals("jdoe-wustl.edu", token.getOtherClaims().get("nickname"));
    }

    @Test
    void removes_the_claim_for_any_other_client() {
        IDToken token = new IDToken();
        token.setNickName("someone-else");
        token.getOtherClaims().put("nickname", "someone-else");
        UserModel user = user("jdoe@wustl.edu", null);
        mapFor("some-app", user, token);
        assertNull(token.getNickName());
        assertFalse(token.getOtherClaims().containsKey("nickname"));
        verify(user, never()).setSingleAttribute(anyString(), anyString());
    }

    @Test
    void runs_after_keycloaks_own_mappers() {
        assertTrue(new ForgejoUsernameMapper().getPriority() > 0);
    }

    @Test
    void registered_under_its_id() {
        assertEquals("scout-forgejo-username-mapper", new ForgejoUsernameMapper().getId());
    }

    private static UserModel user(String username, String saved) {
        UserModel user = mock(UserModel.class);
        when(user.getId()).thenReturn("id-" + username);
        when(user.getUsername()).thenReturn(username);
        when(user.getFirstAttribute(ForgejoUsernameMapper.ATTRIBUTE)).thenReturn(saved);
        return user;
    }

    private static void mapFor(String clientId, UserModel user, IDToken token) {
        ProtocolMapperModel model = new ProtocolMapperModel();
        model.setConfig(new java.util.HashMap<>(Map.of(
                "claim.name", "nickname",
                "id.token.claim", "true",
                ForgejoUsernameMapper.CLIENTS, "forgejo, jupyterhub",
                ForgejoUsernameMapper.RESERVED, "forgejo-admin")));

        ClientModel client = mock(ClientModel.class);
        when(client.getClientId()).thenReturn(clientId);
        AuthenticatedClientSessionModel clientSession = mock(AuthenticatedClientSessionModel.class);
        when(clientSession.getClient()).thenReturn(client);
        ClientSessionContext context = mock(ClientSessionContext.class);
        when(context.getClientSession()).thenReturn(clientSession);

        RealmModel realm = mock(RealmModel.class);
        UserSessionModel userSession = mock(UserSessionModel.class);
        when(userSession.getRealm()).thenReturn(realm);
        when(userSession.getUser()).thenReturn(user);
        UserProvider users = mock(UserProvider.class);
        when(users.searchForUserByUserAttributeStream(any(), anyString(), anyString())).thenReturn(Stream.empty());
        KeycloakSession session = mock(KeycloakSession.class);
        when(session.users()).thenReturn(users);

        new ForgejoUsernameMapper().transformIDToken(token, model, session, userSession, context);
    }
}
