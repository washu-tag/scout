package edu.washu.tag.keycloak.mappers;

import java.text.Normalizer;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.function.Predicate;
import java.util.regex.Pattern;
import java.util.stream.Collectors;
import org.jboss.logging.Logger;
import org.keycloak.models.ClientSessionContext;
import org.keycloak.models.KeycloakSession;
import org.keycloak.models.ProtocolMapperModel;
import org.keycloak.models.RealmModel;
import org.keycloak.models.UserModel;
import org.keycloak.models.UserSessionModel;
import org.keycloak.protocol.oidc.mappers.AbstractOIDCProtocolMapper;
import org.keycloak.protocol.oidc.mappers.OIDCAccessTokenMapper;
import org.keycloak.protocol.oidc.mappers.OIDCAttributeMapperHelper;
import org.keycloak.protocol.oidc.mappers.OIDCIDTokenMapper;
import org.keycloak.protocol.oidc.mappers.UserInfoTokenMapper;
import org.keycloak.provider.ProviderConfigProperty;
import org.keycloak.representations.IDToken;

/**
 * Puts the user's Forgejo username in a claim, for the listed clients only. Forgejo
 * trusts the claim as the account name, so a token for any other client carries no
 * claim at all, even one another mapper wrote.
 *
 * <p>Forgejo usernames can't hold {@code @}, and sites signing in with Microsoft have
 * email addresses as usernames, so {@code @} becomes {@code -}. Everything else follows
 * Forgejo's own normalization, so Forgejo's web sign-in, which normalizes again, and its
 * git gate, which takes the claim as it is, name the same user. A username without
 * those characters, such as a GitHub login, is unchanged.
 *
 * <p>Different usernames can map to the same name, so the first user to get a name
 * keeps it in the {@value #ATTRIBUTE} attribute. A user whose name is taken, reserved
 * or not valid in Forgejo gets no claim until an admin sets the attribute.
 */
public class ForgejoUsernameMapper extends AbstractOIDCProtocolMapper
        implements OIDCAccessTokenMapper, OIDCIDTokenMapper, UserInfoTokenMapper {

    public static final String PROVIDER_ID = "scout-forgejo-username-mapper";
    public static final String CLIENTS = "forgejo.clients";
    public static final String RESERVED = "forgejo.reserved";
    static final String ATTRIBUTE = "forgejo_username";

    private static final Logger log = Logger.getLogger(ForgejoUsernameMapper.class);
    private static final List<ProviderConfigProperty> CONFIG_PROPERTIES = new ArrayList<>();
    private static final Pattern MARKS = Pattern.compile("\\p{Mn}+");
    private static final Pattern REMOVED = Pattern.compile("['´`]");
    private static final Pattern HYPHENATED = Pattern.compile("[\\s~+@]");
    // Forgejo's IsValidUsername with dots allowed (modules/validation/helpers.go).
    private static final Pattern VALID = Pattern.compile("^[\\da-zA-Z][-.\\w]*$");
    private static final Pattern INVALID = Pattern.compile("[-._]{2,}|[-._]$");
    private static final int MAX_LENGTH = 40;

    static {
        CONFIG_PROPERTIES.add(listProperty(CLIENTS, "Clients",
                "Comma-separated client IDs whose tokens get the claim."));
        CONFIG_PROPERTIES.add(listProperty(RESERVED, "Reserved usernames",
                "Comma-separated Forgejo usernames no user may be given, such as Forgejo's admin."));
        OIDCAttributeMapperHelper.addTokenClaimNameConfig(CONFIG_PROPERTIES);
        OIDCAttributeMapperHelper.addIncludeInTokensConfig(CONFIG_PROPERTIES, ForgejoUsernameMapper.class);
    }

    private static ProviderConfigProperty listProperty(String name, String label, String help) {
        ProviderConfigProperty property = new ProviderConfigProperty();
        property.setName(name);
        property.setLabel(label);
        property.setHelpText(help);
        property.setType(ProviderConfigProperty.STRING_TYPE);
        return property;
    }

    static String forgejoUsername(String username) {
        String replaced = username.replace("Æ", "AE").replace("ß", "ss");
        String decomposed = Normalizer.normalize(replaced, Normalizer.Form.NFD);
        String plain = Normalizer.normalize(MARKS.matcher(decomposed).replaceAll(""), Normalizer.Form.NFC);
        return HYPHENATED.matcher(REMOVED.matcher(plain).replaceAll("")).replaceAll("-");
    }

    static boolean usable(String name, Set<String> reserved) {
        return name.length() <= MAX_LENGTH
                && VALID.matcher(name).matches()
                && !INVALID.matcher(name).find()
                && !reserved.contains(name.toLowerCase(Locale.ROOT));
    }

    /** The user's saved Forgejo username, saving a new one if it's free; null if none. */
    static String claimUsername(UserModel user, Set<String> reserved, Predicate<String> takenByOther) {
        String saved = user.getFirstAttribute(ATTRIBUTE);
        if (saved != null && !saved.isBlank()) {
            return saved;
        }
        String name = forgejoUsername(user.getUsername());
        if (!usable(name, reserved)) {
            log.warnf("User %s maps to Forgejo username %s, which is reserved or not valid; set %s by hand",
                    user.getId(), name, ATTRIBUTE);
            return null;
        }
        if (takenByOther.test(name)) {
            log.warnf("User %s maps to Forgejo username %s, which another user has; set %s by hand",
                    user.getId(), name, ATTRIBUTE);
            return null;
        }
        user.setSingleAttribute(ATTRIBUTE, name);
        return name;
    }

    static Set<String> configList(ProtocolMapperModel mappingModel, String key) {
        String value = mappingModel.getConfig().getOrDefault(key, "");
        return Arrays.stream(value.split(","))
                .map(String::trim)
                .filter(s -> !s.isEmpty())
                .map(s -> s.toLowerCase(Locale.ROOT))
                .collect(Collectors.toSet());
    }

    static void removeClaim(IDToken token, String claim) {
        if (IDToken.NICKNAME.equals(claim)) {
            token.setNickName(null);
        }
        token.getOtherClaims().remove(claim);
    }

    @Override
    protected void setClaim(IDToken token, ProtocolMapperModel mappingModel, UserSessionModel userSession,
            KeycloakSession session, ClientSessionContext clientSessionCtx) {
        removeClaim(token, mappingModel.getConfig().get(OIDCAttributeMapperHelper.TOKEN_CLAIM_NAME));
        String clientId = clientSessionCtx.getClientSession().getClient().getClientId();
        if (!configList(mappingModel, CLIENTS).contains(clientId.toLowerCase(Locale.ROOT))) {
            return;
        }
        RealmModel realm = userSession.getRealm();
        UserModel user = userSession.getUser();
        String name = claimUsername(user, configList(mappingModel, RESERVED),
                candidate -> session.users().searchForUserByUserAttributeStream(realm, ATTRIBUTE, candidate)
                        .anyMatch(other -> !other.getId().equals(user.getId())));
        if (name != null) {
            OIDCAttributeMapperHelper.mapClaim(token, mappingModel, name);
        }
    }

    /** Runs after Keycloak's own mappers, so a claim they write can't stand in for this one. */
    @Override
    public int getPriority() {
        return 100;
    }

    @Override
    public String getDisplayCategory() {
        return TOKEN_MAPPER_CATEGORY;
    }

    @Override
    public String getDisplayType() {
        return "Forgejo username";
    }

    @Override
    public String getHelpText() {
        return "The username as Forgejo accepts it, with @ replaced by -, for the listed clients only.";
    }

    @Override
    public List<ProviderConfigProperty> getConfigProperties() {
        return CONFIG_PROPERTIES;
    }

    @Override
    public String getId() {
        return PROVIDER_ID;
    }
}
