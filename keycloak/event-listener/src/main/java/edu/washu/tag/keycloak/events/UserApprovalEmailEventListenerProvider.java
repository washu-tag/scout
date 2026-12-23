package edu.washu.tag.keycloak.events;

import static org.keycloak.models.utils.KeycloakModelUtils.runJobInTransaction;

import edu.washu.tag.keycloak.requiredactions.ScoutTermsRequiredAction;
import java.io.IOException;
import java.util.Map;
import java.util.Optional;
import java.util.concurrent.ExecutorService;
import org.jboss.logging.Logger;
import org.keycloak.email.EmailException;
import org.keycloak.email.EmailSenderProvider;
import org.keycloak.email.EmailTemplateProvider;
import org.keycloak.events.Details;
import org.keycloak.events.Event;
import org.keycloak.events.EventListenerProvider;
import org.keycloak.events.EventListenerTransaction;
import org.keycloak.events.EventType;
import org.keycloak.events.admin.AdminEvent;
import org.keycloak.events.admin.OperationType;
import org.keycloak.events.admin.ResourceType;
import org.keycloak.executors.ExecutorsProvider;
import org.keycloak.http.HttpRequest;
import org.keycloak.models.KeycloakContext;
import org.keycloak.models.KeycloakSession;
import org.keycloak.models.KeycloakSessionFactory;
import org.keycloak.models.RealmModel;
import org.keycloak.models.ThemeManager;
import org.keycloak.models.UserModel;
import org.keycloak.representations.idm.GroupRepresentation;
import org.keycloak.theme.Theme;
import org.keycloak.theme.freemarker.FreeMarkerProvider;
import org.keycloak.util.JsonSerialization;

/**
 * Event listener provider that gates user-pending and admin-approval emails on
 * Terms of Use acceptance: both fire when the user completes the
 * {@link ScoutTermsRequiredAction SCOUT_TERMS} required action, signalled by a
 * {@link EventType#CUSTOM_REQUIRED_ACTION} event whose
 * {@link Details#CUSTOM_REQUIRED_ACTION} detail equals
 * {@link ScoutTermsRequiredAction#ID}. Listening on the required-action event
 * (rather than on LOGIN) means we don't have to re-read the SPI's freshly-
 * written acceptance attrs — the event itself is sufficient evidence, which
 * sidesteps the user-cache read-your-writes hazard post-commit.
 *
 * <p>Email sending is dispatched to {@link ExecutorsProvider}'s managed
 * thread pool so SMTP latency never lands on the user's auth path.
 *
 * <p>It also listens for group membership events to send enabled/disabled
 * emails to users when they are added or removed from the "scout-user" group.
 */
public class UserApprovalEmailEventListenerProvider implements EventListenerProvider {

    private static final Logger log = Logger.getLogger(UserApprovalEmailEventListenerProvider.class);
    private final KeycloakSession session;
    private final EventListenerTransaction tx = new EventListenerTransaction(this::sendEmail, this::sendEmail);
    private final KeycloakSessionFactory sessionFactory;
    private static final String SCOUT_USER_GROUP = "scout-user";
    private static final String EMAIL_TEMPLATE_PARAMETER_USERNAME = "username";
    private static final String EMAIL_TEMPLATE_PARAMETER_SCOUT_URL = "scoutUrl";
    private static final String EMAIL_TEMPLATE_PARAMETER_SCOUT_SITE = "scoutSite";
    private static final String EMAIL_TEMPLATE_PARAMETER_APPROVAL_URL = "approvalUrl";
    private static final String EMAIL_TEMPLATE_PARAMETER_PRODUCT_NAME = "productName";
    private static final String DEFAULT_PRODUCT_NAME = "XNAT";
    private static final String ENV_SCOUT_URL = "KC_SCOUT_URL";
    // Named pool for approval-email sends; ExecutorsProvider returns a shared
    // managed pool keyed by name and handles shutdown on server reload.
    private static final String EMAIL_EXECUTOR_NAME = "scout-users-email";
    // Our own bookkeeping: prevents re-sending the approval email on every
    // re-acceptance (Scout terms re-prompt whenever termsBody changes).
    private static final String ADMIN_APPROVAL_EMAIL_SENT_ATTR = "scout_admin_approval_email_sent_at";
    
    /**
     * Constructor for UserApprovalEmailEventListenerProvider.
     *
     * @param session The current Keycloak session
     */
    public UserApprovalEmailEventListenerProvider(KeycloakSession session) {
        this.session = session;
        this.session.getTransactionManager().enlistAfterCompletion(tx);
        this.sessionFactory = session.getKeycloakSessionFactory();
    }

    /**
     * Trigger pending-approval and admin-approval emails when the user
     * completes the SCOUT_TERMS required action. Filtering on the action ID
     * matters because CUSTOM_REQUIRED_ACTION fires for every SPI-provided
     * required action — any future custom action would otherwise produce
     * spurious approval emails.
     */
    @Override
    public void onEvent(Event event) {
        log.debugf("Received event: %s, type: %s, realm: %s, user: %s, details: %s",
                event.getId(), event.getType(), event.getRealmId(), event.getUserId(), event.getDetails());
        if (isScoutTermsAcceptedEvent(event)) {
            tx.addEvent(event);
        }
    }

    /**
     * Group membership events are admin events. Check if the user is in the
     * scout-user group and send endabled / disabled emails to the user.
     */
    @Override
    public void onEvent(AdminEvent event, boolean includeRepresentation) {
        log.debugf("Received admin event: %s, type: %s, realm: %s, resourcePath: %s, details: %s, representation: %s",
                event.getId(), event.getOperationType(), event.getRealmId(), event.getResourcePath(), event.getDetails(), event.getRepresentation());
        if (isScoutUserGroupMembershipEvent(event)) {
            tx.addAdminEvent(event, includeRepresentation);
        }
    }

    @Override
    public void close() {
    }

    private boolean isScoutTermsAcceptedEvent(Event event) {
        return event.getType() == EventType.CUSTOM_REQUIRED_ACTION
                && event.getRealmId() != null
                && event.getUserId() != null
                && event.getDetails() != null
                && ScoutTermsRequiredAction.ID.equals(
                        event.getDetails().get(Details.CUSTOM_REQUIRED_ACTION));
    }

    private boolean isUserApproved(UserModel user) {
        return user.getGroupsStream()
                .anyMatch(g -> SCOUT_USER_GROUP.equals(g.getName()));
    }

    static boolean isScoutUserGroupMembershipEvent(AdminEvent event) {
        return event.getResourceType() == ResourceType.GROUP_MEMBERSHIP
                && (event.getOperationType() == OperationType.CREATE || event.getOperationType() == OperationType.DELETE)
                && event.getRealmId() != null
                && SCOUT_USER_GROUP.equals(groupName(event.getRepresentation()));
    }

    private static String groupName(String representation) {
        if (representation == null) {
            return null;
        }
        try {
            return JsonSerialization.readValue(representation, GroupRepresentation.class).getName();
        } catch (IOException e) {
            return null;
        }
    }

    /**
     * On SCOUT_TERMS acceptance: send the pending-approval and admin-approval
     * emails unless the user is already in scout-user or has already been
     * notified for this account. Dispatched to a background thread so SMTP
     * latency stays off the user's auth path; the executor handoff completes
     * in microseconds before the redirect is returned.
     *
     * <p>The event itself is proof of acceptance, so the worker does not need
     * to re-read the SPI's {@code scout_terms_hash_accepted} attribute — and
     * therefore doesn't race against user-cache invalidation of the freshly
     * written acceptance attrs.
     */
    private void sendEmail(Event event) {
        ExecutorService executor = session.getProvider(ExecutorsProvider.class)
                .getExecutor(EMAIL_EXECUTOR_NAME);
        String realmId = event.getRealmId();
        String userId = event.getUserId();
        executor.execute(() -> runJobInTransaction(sessionFactory, (KeycloakSession sess) -> {
            RealmModel realm = sess.realms().getRealm(realmId);
            if (realm == null) {
                log.warnf("Realm %s no longer exists; skipping approval email.", realmId);
                return;
            }
            sess.getContext().setRealm(realm);
            UserModel user = sess.users().getUserById(realm, userId);

            if (!isUserValid(user, event, realm)) {
                return;
            }
            if (isUserApproved(user)) {
                log.debugf("User %s is already approved, skipping approval email.", user.getUsername());
                return;
            }
            if (user.getFirstAttribute(ADMIN_APPROVAL_EMAIL_SENT_ATTR) != null) {
                log.debugf("Admin approval email already sent for user %s, skipping.", user.getUsername());
                return;
            }

            Map<String, Object> bodyAttributes = createBodyAttributes(realm, user);

            sendUserPendingApprovalEmail(sess, realm, user, bodyAttributes);
            sendAdminApprovalEmail(sess, realm, bodyAttributes, user);

            user.setSingleAttribute(ADMIN_APPROVAL_EMAIL_SENT_ATTR,
                    Long.toString(System.currentTimeMillis()));
            log.infof("Marked admin approval email as sent for user %s.", user.getUsername());
        }));
    }

    /**
     * Send group membership event emails.
     */
    private void sendEmail(AdminEvent event, boolean includeRepresentation) {
        HttpRequest request = session.getContext().getHttpRequest();
        runJobInTransaction(sessionFactory, (KeycloakSession sess) -> {
            KeycloakContext context = sess.getContext();
            RealmModel realm = sess.realms().getRealm(event.getRealmId());
            context.setRealm(realm);
            context.setHttpRequest(request);
            // Not a user event so we need to get the username from the event details
            Map<String, String> details = event.getDetails();
            String username = details != null ? details.get("username") : null;
            if (username == null) {
                log.warnf("Username not found in event details: %s. Unable to check scout-user group membership.", event.getDetails());
                return;
            }
            UserModel user = sess.users().getUserByUsername(realm, username);
            if (user == null) {
                log.warnf("User %s not found in realm %s. Unable to check scout-user group membership.", username, realm.getName());
                return;
            }
            Map<String, Object> bodyAttributes = createBodyAttributes(realm, user);

            if (event.getOperationType() == OperationType.CREATE) {
                sendUserEnabledEmail(sess, realm, user, bodyAttributes);
            } else if (event.getOperationType() == OperationType.DELETE) {
                sendUserDisabledEmail(sess, realm, user, bodyAttributes);
            }
        });
    }

    private boolean isUserValid(UserModel user, Event event, RealmModel realm) {
        if (user == null) {
            log.warnf("User not found for event: %s, userId: %s, realm: %s", event.getType(), event.getUserId(), realm.getName());
            return false;
        }
        if (user.getEmail() == null || user.getEmail().isEmpty()) {
            log.warnf("User %s does not have an email address set, skipping email notification.", user.getUsername());
            return false;
        }
        log.infof("User found: %s, email: %s. Sending approval emails.", user.getUsername(), user.getEmail());
        return true;
    }

    private void sendUserPendingApprovalEmail(KeycloakSession session, RealmModel realm, UserModel user, Map<String, Object> bodyAttributes) {
        try {
            EmailTemplateProvider emailTemplateProvider = session.getProvider(EmailTemplateProvider.class);
            emailTemplateProvider.setRealm(realm).setUser(user);
            String subject = productName(realm) + " Approval Pending";
            String bodyTemplate = "email-user-pending.ftl";
            emailTemplateProvider.send(subject, bodyTemplate, bodyAttributes);
            log.infof("Pending approval email sent to user: %s, email: %s", user.getUsername(), user.getEmail());
        } catch (Exception e) {
            log.errorf("Failed to send pending approval email for user: %s, email: %s", user.getUsername(), user.getEmail(), e);
        }
    }

    private void sendAdminApprovalEmail(KeycloakSession session, RealmModel realm, Map<String, Object> bodyAttributes, UserModel user) {
        try {
            EmailSenderProvider emailSender = session.getProvider(EmailSenderProvider.class);
            FreeMarkerProvider freeMarker = session.getProvider(FreeMarkerProvider.class);
            ThemeManager themeManager = session.getProvider(ThemeManager.class);
            Theme theme = themeManager.getTheme(realm.getEmailTheme(), Theme.Type.EMAIL);
            // Prefix the site so admins managing multiple Scout environments can
            // tell from the inbox which one a request is for.
            String subject = getScoutSite().map(site -> "[" + site + "] ").orElse("")
                    + "New " + productName(realm) + " User Approval Required";
            // Deep-link the admin straight to the launchpad approval page for this user.
            getApprovalUrl(user).ifPresent(url -> bodyAttributes.put(EMAIL_TEMPLATE_PARAMETER_APPROVAL_URL, url));
            String plaintextBody = freeMarker.processTemplate(bodyAttributes, "text/email-admin-approval.ftl", theme);
            String htmlBody = freeMarker.processTemplate(bodyAttributes, "html/email-admin-approval.ftl", theme);
            emailSender.send(
                    realm.getSmtpConfig(),
                    realm.getSmtpConfig().get("from"),
                    subject,
                    plaintextBody,
                    htmlBody
            );
            log.infof("Admin approval email sent for user: %s, email: %s to admin email: %s",
                    user.getUsername(), user.getEmail(), realm.getSmtpConfig().get("from"));
        } catch (Exception e) {
            log.errorf("Failed to send admin approval email for user: %s, email: %s, admin email: %s",
                    user.getUsername(), user.getEmail(), realm.getSmtpConfig().get("from"), e);
        }
    }

    private void sendUserEnabledEmail(KeycloakSession session, RealmModel realm, UserModel user, Map<String, Object> bodyAttributes) {
        try {
            EmailTemplateProvider emailTemplateProvider = session.getProvider(EmailTemplateProvider.class);
            emailTemplateProvider.setRealm(realm).setUser(user);
            String subject = "Welcome to " + productName(realm);
            String bodyTemplate = "email-user-enabled.ftl";
            emailTemplateProvider.send(subject, bodyTemplate, bodyAttributes);
            log.infof("Approval email sent to user: %s, email: %s", user.getUsername(), user.getEmail());
        } catch (EmailException e) {
            log.errorf("Failed to send user approval email for user: %s, email: %s", user.getUsername(), user.getEmail(), e);
        }
    }

    private void sendUserDisabledEmail(KeycloakSession session, RealmModel realm, UserModel user, Map<String, Object> bodyAttributes) {
        try {
            EmailTemplateProvider emailTemplateProvider = session.getProvider(EmailTemplateProvider.class);
            emailTemplateProvider.setRealm(realm).setUser(user);
            String subject = productName(realm) + " Account Disabled";
            String bodyTemplate = "email-user-disabled.ftl";
            emailTemplateProvider.send(subject, bodyTemplate, bodyAttributes);
            log.infof("Disabled email sent to user: %s, email: %s", user.getUsername(), user.getEmail());
        } catch (EmailException e) {
            log.errorf("Failed to send user disabled email for user: %s, email: %s", user.getUsername(), user.getEmail(), e);
        }
    }

    private Optional<String> getScoutUrl() {
        String scoutUrl = System.getenv(ENV_SCOUT_URL);
        
        if (scoutUrl == null || scoutUrl.isEmpty()) {
            log.errorf("%s environment variable is not set. Unable to find Scout URL for emails.", ENV_SCOUT_URL);
            return Optional.empty();
        }

        if (!scoutUrl.startsWith("http://") && !scoutUrl.startsWith("https://")) {
            scoutUrl = "https://" + scoutUrl;
        }

        return Optional.of(scoutUrl);
    }

    private Optional<String> getScoutSite() {
        return siteLabel(System.getenv(ENV_SCOUT_URL));
    }

    /**
     * Reduce a Scout URL to a bare-host site label for emails. {@link #ENV_SCOUT_URL}
     * is set to {@code server_hostname}, but tolerate a scheme/path in case a site
     * configures it from {@code external_url}.
     *
     * @param scoutUrl the configured Scout URL (host, or full URL)
     * @return the bare host, or empty if nothing usable is configured
     */
    static Optional<String> siteLabel(String scoutUrl) {
        if (scoutUrl == null || scoutUrl.isEmpty()) {
            return Optional.empty();
        }
        String host = scoutUrl.replaceFirst("^https?://", "").replaceFirst("/.*$", "");
        return host.isEmpty() ? Optional.empty() : Optional.of(host);
    }

    private Optional<String> getApprovalUrl(UserModel user) {
        return getScoutUrl().map(base -> approvalUrl(base, user.getId()));
    }

    /**
     * Build the deep-link to the launchpad approval page for a specific user.
     * The launchpad is served at the Scout base URL ({@link #ENV_SCOUT_URL}); the
     * {@code ?user=} parameter opens that user's row in the approval queue.
     *
     * @param scoutBaseUrl the external Scout base URL (scheme + host)
     * @param userId the Keycloak user id to focus
     * @return the launchpad approval-page deep-link
     */
    static String approvalUrl(String scoutBaseUrl, String userId) {
        return scoutBaseUrl.replaceFirst("/+$", "") + "/admin/users?user=" + userId;
    }

    private static String productName(RealmModel realm) {
        return productName(realm.getDisplayName());
    }

    /**
     * The platform's name in emails: the realm's display name, which the realm
     * import sets to the site's product name.
     *
     * @param realmDisplayName the realm's display name
     * @return the trimmed display name, or XNAT when it is unset or blank
     */
    static String productName(String realmDisplayName) {
        if (realmDisplayName == null || realmDisplayName.isBlank()) {
            return DEFAULT_PRODUCT_NAME;
        }
        return realmDisplayName.trim();
    }

    private Map<String, Object> createBodyAttributes(RealmModel realm, UserModel user) {
        Map<String, Object> bodyAttributes = new java.util.HashMap<>();
        bodyAttributes.put(EMAIL_TEMPLATE_PARAMETER_USERNAME, user.getUsername());
        bodyAttributes.put(EMAIL_TEMPLATE_PARAMETER_PRODUCT_NAME, productName(realm));
        getScoutUrl().ifPresent(url -> bodyAttributes.put(EMAIL_TEMPLATE_PARAMETER_SCOUT_URL, url));
        getScoutSite().ifPresent(site -> bodyAttributes.put(EMAIL_TEMPLATE_PARAMETER_SCOUT_SITE, site));
        return bodyAttributes;
    }

}
