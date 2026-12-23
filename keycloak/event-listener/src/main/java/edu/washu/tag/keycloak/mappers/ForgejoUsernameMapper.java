package edu.washu.tag.keycloak.mappers;

import java.text.Normalizer;
import java.util.ArrayList;
import java.util.List;
import java.util.regex.Pattern;
import org.keycloak.models.ProtocolMapperModel;
import org.keycloak.models.UserSessionModel;
import org.keycloak.protocol.oidc.mappers.AbstractOIDCProtocolMapper;
import org.keycloak.protocol.oidc.mappers.OIDCAccessTokenMapper;
import org.keycloak.protocol.oidc.mappers.OIDCAttributeMapperHelper;
import org.keycloak.protocol.oidc.mappers.OIDCIDTokenMapper;
import org.keycloak.protocol.oidc.mappers.UserInfoTokenMapper;
import org.keycloak.provider.ProviderConfigProperty;
import org.keycloak.representations.IDToken;

/**
 * Puts the user's Forgejo username in a claim. Forgejo usernames can't hold {@code @},
 * and sites signing in with Microsoft have email addresses as usernames, so {@code @}
 * becomes {@code -}. Everything else follows Forgejo's own normalization, so Forgejo's
 * web sign-in, which normalizes again, and its git gate, which takes the claim as it is,
 * name the same user. A username without those characters, such as a GitHub login, is
 * unchanged.
 */
public class ForgejoUsernameMapper extends AbstractOIDCProtocolMapper
        implements OIDCAccessTokenMapper, OIDCIDTokenMapper, UserInfoTokenMapper {

    public static final String PROVIDER_ID = "scout-forgejo-username-mapper";

    private static final List<ProviderConfigProperty> CONFIG_PROPERTIES = new ArrayList<>();
    private static final Pattern MARKS = Pattern.compile("\\p{Mn}+");
    private static final Pattern REMOVED = Pattern.compile("['´`]");
    private static final Pattern HYPHENATED = Pattern.compile("[\\s~+@]");

    static {
        OIDCAttributeMapperHelper.addTokenClaimNameConfig(CONFIG_PROPERTIES);
        OIDCAttributeMapperHelper.addIncludeInTokensConfig(CONFIG_PROPERTIES, ForgejoUsernameMapper.class);
    }

    static String forgejoUsername(String username) {
        String replaced = username.replace("Æ", "AE").replace("ß", "ss");
        String decomposed = Normalizer.normalize(replaced, Normalizer.Form.NFD);
        String plain = Normalizer.normalize(MARKS.matcher(decomposed).replaceAll(""), Normalizer.Form.NFC);
        return HYPHENATED.matcher(REMOVED.matcher(plain).replaceAll("")).replaceAll("-");
    }

    @Override
    protected void setClaim(IDToken token, ProtocolMapperModel mappingModel, UserSessionModel userSession) {
        OIDCAttributeMapperHelper.mapClaim(token, mappingModel, forgejoUsername(userSession.getUser().getUsername()));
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
        return "The username as Forgejo accepts it, with @ replaced by -.";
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
