package edu.washu.tag.keycloak.events;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

import java.util.List;
import org.junit.jupiter.api.Test;
import org.keycloak.models.ClientModel;
import org.keycloak.models.RealmModel;
import org.keycloak.models.UserModel;

class AppViewGrantsTest {

    @Test
    void parses_comma_separated_grant() {
        assertEquals(List.of("a", "b"), AppViewGrants.parse(" a, b ,,a"));
        assertEquals(List.of(), AppViewGrants.parse(""));
        assertEquals(List.of(), AppViewGrants.parse(null));
    }

    @Test
    void user_has_no_grant() {
        assertNull(AppViewGrants.of(mock(RealmModel.class), mock(UserModel.class)));
    }

    @Test
    void service_account_has_its_clients_grant() {
        RealmModel realm = mock(RealmModel.class);
        ClientModel client = mock(ClientModel.class);
        when(realm.getClientById("c-1")).thenReturn(client);
        when(client.getAttribute(AppViewGrants.CLIENT_ATTRIBUTE)).thenReturn("patient_id_links");
        UserModel user = mock(UserModel.class);
        when(user.getServiceAccountClientLink()).thenReturn("c-1");

        assertEquals(List.of("patient_id_links"), AppViewGrants.of(realm, user));
    }

    @Test
    void service_account_whose_client_grants_nothing_has_empty_grant() {
        RealmModel realm = mock(RealmModel.class);
        when(realm.getClientById("c-1")).thenReturn(mock(ClientModel.class));
        UserModel user = mock(UserModel.class);
        when(user.getServiceAccountClientLink()).thenReturn("c-1");

        assertEquals(List.of(), AppViewGrants.of(realm, user));
    }
}
