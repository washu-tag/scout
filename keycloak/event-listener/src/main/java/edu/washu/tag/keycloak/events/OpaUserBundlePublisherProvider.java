package edu.washu.tag.keycloak.events;

import java.util.List;
import java.util.stream.Collectors;
import org.keycloak.events.Event;
import org.keycloak.events.EventListenerProvider;
import org.keycloak.events.admin.AdminEvent;
import org.keycloak.events.admin.OperationType;
import org.keycloak.events.admin.ResourceType;
import org.keycloak.models.ClientModel;
import org.keycloak.models.GroupModel;
import org.keycloak.models.KeycloakSession;
import org.keycloak.models.RealmModel;
import org.keycloak.models.UserModel;

/**
 * Per-session event listener that forwards Keycloak admin user changes to
 * {@link OpaUserBundlePublisherProviderFactory}'s in-memory snapshot. The
 * factory is responsible for debouncing the resulting publish to MinIO;
 * this class only translates between Keycloak's event model and the
 * factory's mutation API.
 *
 * <p>Events handled:
 * <ul>
 *   <li>{@link OperationType#CREATE CREATE} / {@link OperationType#UPDATE UPDATE}
 *       on a {@link ResourceType#USER USER} — read the user row and
 *       upsert into the snapshot.</li>
 *   <li>{@link OperationType#DELETE DELETE} on a {@link ResourceType#USER USER}
 *       — remove the user from the snapshot.</li>
 *   <li>Any event on a {@link ResourceType#CLIENT CLIENT} — re-snapshot its service
 *       account, whose app-view grant lives on the client (ADR 0048), or drop it
 *       when the client is gone or no longer has one.</li>
 * </ul>
 * All other events (user-level login/logout/password-reset, non-USER
 * admin events) are no-ops — they don't change AuthZ-relevant state.
 */
public class OpaUserBundlePublisherProvider implements EventListenerProvider {

    private final KeycloakSession session;
    private final OpaUserBundlePublisherProviderFactory factory;

    OpaUserBundlePublisherProvider(KeycloakSession session,
                                   OpaUserBundlePublisherProviderFactory factory) {
        this.session = session;
        this.factory = factory;
    }

    @Override
    public void onEvent(Event event) {
        // User-level events don't carry AuthZ-relevant state changes.
        // Attribute updates happen via the admin API and are handled
        // in the AdminEvent path below.
    }

    @Override
    public void onEvent(AdminEvent event, boolean includeRepresentation) {
        if (!factory.isEnabled()) {
            return;
        }
        ResourceType rt = event.getResourceType();
        if (rt == ResourceType.CLIENT) {
            upsertServiceAccount(event.getRealmId(), extractId(event.getResourcePath(), "clients/"));
            return;
        }
        // USER covers attribute changes; GROUP_MEMBERSHIP covers add/remove
        // from groups (e.g., scout-user), which the rego policy's approval
        // gate reads from `user_attrs.groups`. Without handling the latter,
        // dropping a user from scout-user wouldn't propagate to the bundle.
        if (rt != ResourceType.USER && rt != ResourceType.GROUP_MEMBERSHIP) {
            return;
        }
        OperationType op = event.getOperationType();
        String userId = extractId(event.getResourcePath(), "users/");
        if (userId == null) {
            return;
        }

        if (rt == ResourceType.GROUP_MEMBERSHIP) {
            // CREATE = added to group, DELETE = removed. Either way, re-snapshot
            // the user with its current group list.
            if (op == OperationType.CREATE || op == OperationType.DELETE) {
                upsertFromCurrentState(event.getRealmId(), userId);
            }
            return;
        }

        switch (op) {
            case CREATE, UPDATE -> upsertFromCurrentState(event.getRealmId(), userId);
            case DELETE -> handleDelete(event, userId);
            default -> {
                // ACTION (password reset, etc.) doesn't change attributes;
                // skip to keep publish noise down.
            }
        }
    }

    @Override
    public void close() {
    }

    private void upsertFromCurrentState(String realmId, String userId) {
        RealmModel realm = bindRealm(realmId);
        if (realm == null) {
            return;
        }
        upsert(realm, userId, session.users().getUserById(realm, userId));
    }

    private void upsertServiceAccount(String realmId, String clientId) {
        RealmModel realm = clientId == null ? null : bindRealm(realmId);
        if (realm == null) {
            return;
        }
        ClientModel client = realm.getClientById(clientId);
        UserModel user = client == null ? null : session.users().getServiceAccount(client);
        if (user == null) {
            factory.removeServiceAccountOf(clientId);
            return;
        }
        upsert(realm, user.getId(), user);
    }

    private void upsert(RealmModel realm, String userId, UserModel user) {
        if (user == null || user.getUsername() == null) {
            return;
        }
        List<String> groups = user.getGroupsStream()
                .map(GroupModel::getName)
                .collect(Collectors.toList());
        factory.recordServiceAccount(user.getServiceAccountClientLink(), userId);
        factory.upsertUser(userId, user.getUsername(), user.isEnabled(), groups,
                user.getAttributes(), AppViewGrants.of(realm, user));
    }

    private RealmModel bindRealm(String realmId) {
        RealmModel realm = session.realms().getRealm(realmId);
        if (realm != null) {
            // The user provider's validateUser path needs a realm-bound
            // session context (InfinispanOrganizationProvider.getRealm).
            // AdminEvent listeners receive a session whose context isn't
            // guaranteed to have the realm set — bind it explicitly so
            // user lookups don't throw mid-call.
            session.getContext().setRealm(realm);
        }
        return realm;
    }

    private void handleDelete(AdminEvent event, String userId) {
        // The user row is gone by the time DELETE fires, so we read the
        // username from the event's details map — Keycloak puts it there
        // specifically for this case. If it's missing (e.g., a transport
        // that strips details), the factory falls back to its
        // userId->username map to resolve the entry to remove.
        String username = event.getDetails() != null ? event.getDetails().get("username") : null;
        factory.removeUser(userId, username);
    }

    private static String extractId(String resourcePath, String prefix) {
        if (resourcePath == null || !resourcePath.startsWith(prefix)) {
            return null;
        }
        // resourcePath shape: "users/{userId}" or "users/{userId}/role-mappings/...",
        // and the same for "clients/{clientId}".
        return resourcePath.substring(prefix.length()).split("/", 2)[0];
    }
}
