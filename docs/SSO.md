# Single sign-on

FeedFactory can sign you in through any OpenID Connect provider. Single sign-on decides who may
enter; everyone allowed in shares the same feeds and settings.

Tested end to end with Authelia 4.39, authentik 2026.8 and Keycloak 26.8. The commercial providers below
use the same standard but have not been tested; their steps come from their documented behaviour.

## Setup

1. At the provider, create a **confidential web application** using the **authorization code** flow, with
   this redirect address:

   ```
   https://feeds.example.com/api/auth/oidc/callback
   ```

2. Put the settings in `.env` and run `docker compose up -d`:

   ```bash
   PUBLIC_URL="https://feeds.example.com"   # the address you open the app at
   OIDC_ISSUER="https://id.example.com"     # see your provider below
   OIDC_CLIENT_ID="feedfactory"
   OIDC_CLIENT_SECRET="..."
   OIDC_NAME="authentik"                    # shown on the button
   OIDC_ALLOWED_EMAILS="you@example.com"    # who may sign in
   ```

3. Sign in. Once that works, `PASSWORD_LOGIN="false"` turns the local account off.

### Who may sign in

At least one list is required, and the app does not start without one: with a public provider such as
Google, anyone with an account could enter otherwise. A person needs to match only one of them.

| Variable | Matches |
|---|---|
| `OIDC_ALLOWED_EMAILS` | Email addresses the provider reports as verified |
| `OIDC_ALLOWED_GROUPS` | Groups, read from the claim named in `OIDC_GROUPS_CLAIM` (`groups` by default) |
| `OIDC_ALLOWED_SUBJECTS` | The provider's permanent user ID, the strictest choice |

When someone is refused, the server log shows the subject, email and groups the provider sent.

`OIDC_REQUIRE_VERIFIED_EMAIL="false"` also accepts unverified addresses. Use it only if you run the
provider and users cannot change their own address there.

## Providers

### authentik

Create an application with an **OAuth2/OpenID** provider. Client type: confidential. Select a **signing
key**, and on versions that offer **grant types**, enable *Authorization Code*.

```bash
OIDC_ISSUER="https://auth.example.com/application/o/feedfactory/"   # ends with the application slug
OIDC_ALLOWED_GROUPS="feedfactory"
```

authentik reports every email address as unverified by default, so prefer groups.

### Authelia

```yaml
identity_providers:
  oidc:
    clients:
      - client_id: feedfactory
        client_name: FeedFactory
        client_secret: '$pbkdf2-sha512$...'   # authelia crypto hash generate pbkdf2
        authorization_policy: two_factor
        require_pkce: true
        pkce_challenge_method: S256
        redirect_uris:
          - https://feeds.example.com/api/auth/oidc/callback
        scopes: [openid, email, profile, groups]
        token_endpoint_auth_method: client_secret_basic
```

```bash
OIDC_ISSUER="https://auth.example.com"
OIDC_CLIENT_SECRET="..."                     # the plain secret, not the hash
OIDC_SCOPES="openid email profile groups"    # "groups" is needed only for OIDC_ALLOWED_GROUPS
```

### Keycloak

Create an OpenID Connect client with *Client authentication* on.

```bash
OIDC_ISSUER="https://keycloak.example.com/realms/home"
```

To allow groups, add a *Group Membership* mapper named `groups` to the client and turn *Full group path* off.

### Google

Create an OAuth client of type *Web application* in the Google Cloud console. Google sends no groups.

```bash
OIDC_ISSUER="https://accounts.google.com"
```

### Microsoft Entra ID

Register an application for **this organization only**. Entra does not say whether an email address is
verified, so use groups or subjects. For groups, add the *groups claim* under *Token configuration*; its
values are group object IDs, not names.

```bash
OIDC_ISSUER="https://login.microsoftonline.com/<tenant ID>/v2.0"
```

### Okta

```bash
OIDC_ISSUER="https://<your-org>.okta.com"
```

For groups, add a *groups claim* on the application's sign-on settings.

### Auth0

```bash
OIDC_ISSUER="https://<your-tenant>.auth0.com/"
```

Groups or roles need an Action that adds them to the ID token. Set `OIDC_GROUPS_CLAIM` to the claim's name.

## Problems

The browser shows only a general message; the reason is in `docker compose logs feedfactory`, on lines
starting with `[Auth]`.

- **`CERTIFICATE_VERIFY_FAILED`:** the provider uses your own certificate authority. Mount a bundle that
  contains it into the backend and set `REQUESTS_CA_BUNDLE` to its path.
- **"The provider calls itself ...":** set `OIDC_ISSUER` to the address in the message.
- **"The sign-in expired or was started in another browser":** open the app at exactly `PUBLIC_URL`.
- **Locked out:** remove `PASSWORD_LOGIN`, then run
  `docker compose exec feedfactory python auth.py reset-password`.

## Good to know

- Sessions last `SESSION_DAYS` (30). Changing the provider or the lists signs everyone out who came
  through single sign-on. Disabling an account at the provider does not end a session already open here; use
  *Settings, Login & Security, Sign out other devices*.
- Signing out ends the FeedFactory session only. You stay signed in at the provider.
