**Parity: 36/36 rows match** (Flagsmith Python SDK, server-side key per environment).

| Flag | Environment | Identity | Before (old code) | After (Flagsmith) | Match |
|---|---|---|---|---|---|
| `ld_disable_asset_upload` | development |  | off | off | ✅ |
| `ld_disable_background_tasks` | development |  | off | off | ✅ |
| `ld_disable_login_form` | development |  | off | off | ✅ |
| `ld_disable_url_validation` | development |  | off | off | ✅ |
| `ld_enable_auth_proxy` | development |  | off | off | ✅ |
| `ld_enable_oidc` | development |  | on | on | ✅ |
| `ld_enable_refresh_favicons` | development |  | on | on | ✅ |
| `ld_enable_snapshots` | development |  | off | off | ✅ |
| `ld_preview_max_size` | development |  | `5242880` | `5242880` | ✅ |
| `ld_session_cookie_age` | development |  | `1209600` | `1209600` | ✅ |
| `ld_singlefile_timeout_sec` | development |  | `120.0` | `120.0` | ✅ |
| `ld_snapshot_pdf_max_size` | development |  | `15728640` | `15728640` | ✅ |
| `ld_disable_asset_upload` | staging |  | off | off | ✅ |
| `ld_disable_background_tasks` | staging |  | off | off | ✅ |
| `ld_disable_login_form` | staging |  | off | off | ✅ |
| `ld_disable_url_validation` | staging |  | off | off | ✅ |
| `ld_enable_auth_proxy` | staging |  | off | off | ✅ |
| `ld_enable_oidc` | staging |  | off | off | ✅ |
| `ld_enable_refresh_favicons` | staging |  | on | on | ✅ |
| `ld_enable_snapshots` | staging |  | off | off | ✅ |
| `ld_preview_max_size` | staging |  | `5242880` | `5242880` | ✅ |
| `ld_session_cookie_age` | staging |  | `1209600` | `1209600` | ✅ |
| `ld_singlefile_timeout_sec` | staging |  | `120.0` | `120.0` | ✅ |
| `ld_snapshot_pdf_max_size` | staging |  | `15728640` | `15728640` | ✅ |
| `ld_disable_asset_upload` | production |  | off | off | ✅ |
| `ld_disable_background_tasks` | production |  | off | off | ✅ |
| `ld_disable_login_form` | production |  | off | off | ✅ |
| `ld_disable_url_validation` | production |  | off | off | ✅ |
| `ld_enable_auth_proxy` | production |  | off | off | ✅ |
| `ld_enable_oidc` | production |  | off | off | ✅ |
| `ld_enable_refresh_favicons` | production |  | on | on | ✅ |
| `ld_enable_snapshots` | production |  | off | off | ✅ |
| `ld_preview_max_size` | production |  | `5242880` | `5242880` | ✅ |
| `ld_session_cookie_age` | production |  | `1209600` | `1209600` | ✅ |
| `ld_singlefile_timeout_sec` | production |  | `120.0` | `120.0` | ✅ |
| `ld_snapshot_pdf_max_size` | production |  | `15728640` | `15728640` | ✅ |

**Repo tests before migration:** `python -m pytest -q -p no:cacheprovider -n auto` → 1377 passed, 3 failed, 0 errors (18.1s)

**Repo tests after migration:** `python -m pytest -q -p no:cacheprovider -n auto` → 1377 passed, 3 failed, 0 errors (19.3s)
