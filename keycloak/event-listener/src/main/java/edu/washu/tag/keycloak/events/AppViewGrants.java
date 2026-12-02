package edu.washu.tag.keycloak.events;

import java.util.Arrays;
import java.util.List;
import org.keycloak.models.ClientModel;
import org.keycloak.models.RealmModel;
import org.keycloak.models.UserModel;

/**
 * The app views a service account may read through Trino. The fragment reconciler keeps
 * them, comma-separated, in an attribute on the service account's client (ADR 0048).
 */
final class AppViewGrants {

    static final String CLIENT_ATTRIBUTE = "scout.app-views";

    private AppViewGrants() {
    }

    /**
     * The grant of {@code user}'s client: empty when the client grants nothing, and null
     * when {@code user} is not a service account.
     */
    static List<String> of(RealmModel realm, UserModel user) {
        String clientId = user.getServiceAccountClientLink();
        if (clientId == null) {
            return null;
        }
        ClientModel client = realm.getClientById(clientId);
        return parse(client == null ? null : client.getAttribute(CLIENT_ATTRIBUTE));
    }

    static List<String> parse(String raw) {
        if (raw == null) {
            return List.of();
        }
        return Arrays.stream(raw.split(","))
                .map(String::trim)
                .filter(view -> !view.isEmpty())
                .distinct()
                .toList();
    }
}
