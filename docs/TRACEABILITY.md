# Traceability

Every requirement ID in the specification maps to the code that implements it and the test
that proves it (spec section 0, item 1), or to "not implemented" with a reason. Test files are
under `tests/`; `::name` is a test function.

## Requirements

| ID | Requirement | Code | Tests |
|---|---|---|---|
| AUTH-F1 | Registration with email or phone | `app/modules/identity/service.py` `register`, `router.py` `POST /auth/register` | `integration/test_identity_auth.py` (registration section), `test_identity_edge_cases.py::test_racing_registration_with_the_same_email_is_a_conflict_not_a_crash` |
| AUTH-F2 | OTP phone verification | `service.py` `request_phone_otp`, `verify_phone_otp` | `integration/test_identity_otp_and_reset.py` (AUTH-F2 section) |
| AUTH-F3 | Login and logout (logout revokes the refresh token) | `service.py` `login`, `logout` | `test_identity_auth.py` (login and logout sections) |
| AUTH-F4 | JWT access + rotating refresh token, reuse detection | `app/core/auth.py`, `service.py` `refresh`, `_revoke_token_family` | `test_identity_auth.py` (access tokens, refresh sections), `unit/test_auth_and_clock.py` |
| AUTH-F5 | Password reset, single-use and expiring | `service.py` `request_password_reset`, `reset_password` | `test_identity_otp_and_reset.py` (AUTH-F5 section) |
| AUTH-F6 | Profile management; contact change re-triggers verification | `service.py` `get_user`, `update_me` | `integration/test_identity_profile_and_admin.py` (AUTH-F6 section) |
| AUTH-F7 | Role-based permissions in one dependency layer (matrix 3.2) | `app/core/auth.py` `ROLE_CAPABILITIES`, `app/core/deps.py` `require` | `integration/test_rbac_matrix.py::test_permission_matrix_cell_AUTH_F7` (all 32 cells) |
| AUTH-F8 | Suspension by admin, self-deactivation | `service.py` `suspend_user`, `reactivate_user`, `deactivate_me` | `test_identity_profile_and_admin.py` (AUTH-F8 sections) |
| AUTH-R1 | A user can be both Driver and Host | `app/core/auth.py` `Principal.can` (union of roles) | `test_rbac_matrix.py::test_several_roles_grant_the_union_AUTH_R1`, `test_identity_auth.py::test_a_user_can_be_both_driver_and_host_AUTH_R1` |
| AUTH-R2 | Suspended user is blocked: no login, no refresh, existing tokens rejected | `service.py` `load_principal`, `login`, `refresh` | `test_identity_auth.py::test_suspended_user_cannot_log_in_AUTH_R2`, `::test_existing_access_token_stops_working_once_the_user_is_suspended_AUTH_R2`, `::test_suspended_user_cannot_refresh_AUTH_R2`, `test_rbac_matrix.py::test_suspended_user_is_blocked_whatever_their_roles_AUTH_R2` |
| AUTH-R3 | Sensitive changes need a session and the current password | `service.py` `_check_current_password` | `test_identity_profile_and_admin.py::test_sensitive_changes_need_the_current_password_AUTH_R3`, `::test_user_can_deactivate_their_own_account_with_their_password` |
| AUTH-R4 | Administrative actions are audited | `service.py` `suspend_user`, `reactivate_user` via `app/core/audit.py` | `test_identity_profile_and_admin.py::test_admin_suspension_is_audited_with_before_and_after_AUTH_R4`, `::test_admin_reactivation_is_audited_AUTH_R4` |
| ADMIN-R1 | Audit log with before/after (infrastructure; the admin endpoints come in later gates) | `app/core/audit.py`, migration `0002` trigger | `integration/test_audit_log.py::test_audit_logs_are_append_only_ADMIN_R1` |
| HOST-F1 | Become a host: HOST role added, host record NOT_SUBMITTED | `app/modules/host/service.py` `become_host`, `identity/service.py` `grant_role` | `integration/test_host_onboarding.py``::test_host_f1_driver_becomes_host_once`, `::test_host_f1_user_already_holding_host_role_gets_a_profile` |
| HOST-F2 | Identity document upload and identity number, encrypted | `host/service.py` `add_document`, `submit_verification`; `app/core/crypto.py` | `::test_host_f2_f4_f5_submission_stores_encrypted_values_and_returns_masks`, `::test_host_r2_documents_are_private_random_named_and_owner_or_admin_only` |
| HOST-F3 | Verified phone or email before submission | `host/service.py` `submit_verification` | `::test_host_f3_submission_requires_verified_contact_and_identity_document` |
| HOST-F4 | Bank details encrypted, returned masked | `host/service.py` `_bank_view`, `app/core/crypto.py` `mask` | `::test_host_f2_f4_f5_submission_stores_encrypted_values_and_returns_masks`, `unit/test_crypto_storage_uploads.py` |
| HOST-F5 | Ownership declaration required to submit | `host/service.py` `submit_verification` | `::test_host_f3_submission_requires_verified_contact_and_identity_document`, `::test_submission_validates_fields` |
| HOST-F6 | Verification states, rejection with reason, resubmission, suspension | `host/service.py` `review_host`, `suspend_host` (D18) | `::test_host_f6_full_lifecycle_with_rejection_and_resubmission`, `::test_host_f6_every_admin_transition` (all 18 pairs), `::test_suspension_from_every_status_and_not_twice` |
| HOST-R1 | Unverified hosts may draft but not publish | `listing/service.py` `activate` | `integration/test_listings.py``::test_host_r1_draft_host_can_create_but_not_publish`, `integration/test_gate2_end_to_end.py` |
| HOST-R2 | Documents private, random names, owner/admin endpoints, size/type checked | `app/core/storage.py`, `app/core/uploads.py` `check_document`, `host/router.py` | `::test_host_r2_documents_are_private_random_named_and_owner_or_admin_only`, `::test_host_r2_document_type_and_size_are_validated` |
| HOST-R3 | Sensitive change: back to PENDING, listings stay live, admin queue notified | `host/service.py` `submit_verification`, `HostStanding.listings_may_stay_live` | `::test_host_r3_sensitive_change_sends_verified_host_back_to_pending`, `integration/test_host_standing_and_listings.py``::test_host_r3_listings_stay_live_during_reverification_and_go_offline_on_rejection` |
| HOST-R4 | Admin suspends a host; their listings go offline | `host/service.py` `suspend_host`, `listing/handlers.py`, `listing/service.py` `deactivate_all_for_host` | `integration/test_host_standing_and_listings.py``::test_host_r4_suspension_takes_every_listing_offline` |
| LIST-F1 | Create a listing | `listing/service.py` `create_listing` | `integration/test_listings.py``::test_list_f1_create_listing_stores_every_attribute`, `::test_list_f1_invalid_fields_are_rejected` |
| LIST-F2 | Update a listing (re-review rule D19) | `listing/service.py` `update_listing` | `::test_list_f2_operational_edits_stay_live`, `::test_list_f2_content_edits_go_back_to_moderation`, `::test_list_f2_unchanged_values_change_nothing` |
| LIST-F3 | Photos (cleaned, at most 8) | `listing/service.py` `add_image`, `delete_image`; `app/core/uploads.py` `clean_photo` | `::test_list_f3_photos_are_cleaned_served_and_capped_at_eight`, `::test_list_f3_photo_type_and_size_are_validated`, `::test_list_f3_deleting_a_photo_removes_the_file_and_sends_back_to_review` |
| LIST-F4 | Location from a map pin (stored as a geography point) | `listing/models.py` `location`, `listing/service.py` `_point` | `::test_list_f1_create_listing_stores_every_attribute` |
| LIST-F5..F7 | Parking type, vehicle types, features | `listing/schemas.py`, CHECK constraints in `listing/models.py` | `::test_list_f1_invalid_fields_are_rejected`, `::test_database_constraints_back_the_validation` |
| LIST-F8 | Hourly, daily, monthly prices (at least one) | `listing/schemas.py`, `listing/service.py` `update_listing` | `::test_list_f8_clearing_one_price_keeps_the_others`, `::test_list_f2_invalid_updates_are_rejected` |
| LIST-F9 | Enable or disable a listing | `listing/service.py` `activate`, `deactivate` | `::test_list_f9_activate_and_deactivate_are_idempotent_and_audited`, `::test_list_f9_refused_listings_cannot_be_switched_on` |
| LIST-R1 | Valid coordinates (`INVALID_LOCATION`) | `listing/service.py` `_check_location` | `::test_list_r1_location_must_be_on_earth`, `::test_list_r1_boundary_coordinates_are_valid` |
| LIST-R2 | Only verified hosts publish; admin moderation; live = active + approved + host in good standing | `listing/service.py` `activate`, `moderate`, `_is_live` | `::test_list_r2_only_active_approved_listings_of_good_hosts_are_public`, `::test_list_r2_every_moderation_transition` (all 12 pairs) |
| LIST-R3 | Inactive listings take no new bookings | `listing/service.py` `deactivate`, `_is_live` (bookings check it from Gate 4) | `::test_list_r2_only_active_approved_listings_of_good_hosts_are_public` |
| LIST-R4 | Existing bookings honoured; `cancel_existing` option | Not implemented: needs bookings (Gate 4, D24) | - |
| LIST-R5 | Price changes never alter confirmed bookings | Not implemented: price snapshots arrive with bookings (Gate 4, D24) | - |
| LIST-R6 | Capacity not below booked slots (`CAPACITY_CONFLICT`) | Not implemented: needs bookings (Gate 4, D24) | - |
| LIST-R7 | Create/update/activate/deactivate/moderate audited | `listing/service.py` `_record` | `::test_list_f1_new_listing_is_audited_and_announced`, `::test_list_f9_activate_and_deactivate_are_idempotent_and_audited`, `::test_list_r2_every_moderation_transition` |
| ADMIN-F2 | Host verification queue and actions | `host/router.py` `/admin/hosts...` | `integration/test_host_onboarding.py``::test_admin_queue_filters_by_status_pages_and_shows_contact`, `::test_admin_host_endpoints_are_admin_only` |
| ADMIN-F3 | Listing moderation queue and actions | `listing/router.py` `/admin/listings...` | `integration/test_listings.py``::test_moderation_queue_lists_by_status_and_is_admin_only` |
| GEO-F1 | Current-location discovery | `frontend/js/pages/search.js` (Use my location → `/search/nearby`) | Checked in the browser (F2); the endpoint: `integration/test_geo_search.py::test_geo_f3_radius_includes_exactly_the_listings_within_it` |
| GEO-F2 | Search by map viewport | `search.js` "Search this area" → `/search/bbox` | Checked in the browser; the endpoint: `::test_geo_f4_box_includes_exactly_the_listings_inside` |
| GEO-F3 | Radius search (`ST_DWithin` on geography) | `listing/service.py` `find_live_spots`, `geo/service.py` `search_nearby`, `geo/router.py` `GET /search/nearby` | `::test_geo_f3_radius_includes_exactly_the_listings_within_it`, `::test_geo_distances_match_known_landmarks`, `::test_nearby_rejects_bad_parameters`, `::test_search_queries_use_the_spatial_indexes` |
| GEO-F4 | Bounding-box search (`::geometry && ST_MakeEnvelope`) | `listing/service.py` `find_live_spots`, `geo/service.py` `search_bbox`, `GET /search/bbox` | `::test_geo_f4_box_includes_exactly_the_listings_inside`, `::test_bbox_rejects_bad_boxes`, `::test_search_queries_use_the_spatial_indexes` |
| GEO-F5 | Map pin clustering (client side) | `frontend/js/map.js` `clusterGroup` (Leaflet.markercluster), `search.js` `renderMarkers` | Checked in the browser; vendored files: `unit/test_frontend_files.py::test_vendored_files_match_their_recorded_hashes` |
| GEO-F6 | Price filter against the booking type's rate | `listing/service.py` `_filter_conditions` (D25) | `::test_geo_f6_price_filter_uses_the_booking_types_rate` |
| GEO-F7 | Parking type filter | `_filter_conditions` | `::test_geo_f7_f9_type_vehicle_and_feature_filters` |
| GEO-F8 | Feature filter (all requested present) | `_filter_conditions` | `::test_geo_f7_f9_type_vehicle_and_feature_filters` |
| GEO-F9 | Vehicle compatibility filter | `_filter_conditions` | `::test_geo_f7_f9_type_vehicle_and_feature_filters` |
| GEO-F10 | Availability filter (`start`, `end`) | Not implemented: needs availability and bookings (Gate 4); the parameters are refused until then (D25) | `::test_nearby_rejects_bad_parameters` |
| GEO-F11 | Distance ranking (`ST_Distance`, metres) | `find_live_spots` | `::test_geo_f11_results_are_nearest_first`, `::test_geo_distances_match_known_landmarks` |
| GEO-F12 | Price ranking | `find_live_spots` (D25) | `::test_geo_f12_price_sort_is_cheapest_first_then_nearest` |
| GEO (search requirements) | Only live listings; pagination; current prices | `listing/service.py` `_live_conditions`, `host/service.py` `host_ids_hiding_listings` | `::test_geo_search_shows_listings_only_of_hosts_in_good_standing_LIST_R2`, `::test_geo_search_excludes_listings_that_are_off_or_not_approved_LIST_R2`, `::test_hidden_hosts_are_exactly_those_whose_listings_may_not_stay_live`, `::test_pagination_walks_every_result_once`, `::test_results_carry_what_a_card_shows_and_nothing_private` |
| GEO-R1 | Cache by geohash cell and filters, invalidated by version counters, re-validated | `app/modules/geo/cache.py`, `geo/service.py` `_cached_candidates`, `geo/handlers.py`, `geo/geohash.py` (D26) | `integration/test_geo_cache.py` (`::test_geo_r1_repeat_searches_in_one_cell_hit_the_cache`, `::test_geo_r1_cached_candidates_are_rechecked_against_the_database`, `::test_geo_r1_listing_events_make_cached_lists_stale`, `::test_geo_r1_cached_and_uncached_searches_always_agree`, `::test_search_works_without_redis`), `unit/test_geohash.py::test_candidate_circle_holds_everything_any_searcher_in_the_cell_can_find_GEO_R1` |
| GEO-R2 | A `search_events` row per search with the session id | `geo/models.py` `SearchEvent`, `geo/service.py` `_record`, migration `0004` (D27) | `::test_geo_r2_each_search_writes_a_search_event`, `::test_geo_r2_later_pages_and_bad_session_headers` |

Not implemented yet, by design: the risk flag raised on refresh-token reuse (the event is
published; the Risk module consumes it in Gate 8), email verification (no endpoint in the
spec), `platform_config` (later gate), LIST-R4 to R6 and GEO-F10, which need bookings
(Gate 4), and cache invalidation by bookings (GEO-R1's free-slot part, Gate 4).
Gate 2's exit criterion, host to verified to active listing end to end, is
`integration/test_gate2_end_to_end.py::test_g2_host_verified_active_listing_flow`.
Gate 3's exit criterion: the geo tests above pass, and search p95 is measured with
`scripts/bench_search.py` (results in the README, D32).

## Cross-cutting items

| Spec item | Code | Tests |
|---|---|---|
| 6.2 Module boundary rules 1-2 | `pyproject.toml` `[tool.importlinter]`, `tests/architecture/contracts.py` | `architecture/test_boundaries.py` |
| 6.2 rule 3: services contain no HTTP concepts | `pyproject.toml` (forbidden contract) | `architecture/test_boundaries.py::test_no_http_contract_catches_a_service_importing_fastapi` |
| 6.2 rule 4: providers behind interfaces | `app/core/messaging.py` | `integration/test_messaging.py` |
| 6.4 Outbox, worker with SKIP LOCKED, retries | `app/core/outbox.py`, `app/worker.py` | `integration/test_outbox.py`, `integration/test_worker.py` |
| 6.4 Audit rows with actor, before/after, request id, IP | `app/core/audit.py` | `integration/test_audit_log.py` |
| 6.4 One clock for tests to freeze | `app/core/clock.py` | `unit/test_auth_and_clock.py` |
| 6.4 Request IDs | `app/core/request_context.py` | `integration/test_request_context.py` |
| 6.4 / 14.2 Error envelope | `app/core/errors.py`, `app/core/request_context.py` | `integration/test_errors.py` |
| 7.2 Append-only tables (`forbid_mutation`) | `alembic/versions/0002_identity_audit_outbox.py` | `integration/test_audit_log.py::test_audit_logs_are_append_only_ADMIN_R1` |
| 13 / 16.3 Rate limiting, Redis fallback | `app/core/rate_limit.py`, limits in `identity/router.py` | `integration/test_rate_limit.py`, `test_identity_otp_and_reset.py::test_otp_requests_are_rate_limited` |
| 14.3 `/healthz`, `/readyz`, `/metrics` | `app/core/health.py`, `app/core/metrics.py` | `integration/test_health.py` |
| 13 `/readyz` reports Redis as degraded, not down | `app/core/health.py`, `app/core/redis.py` | `test_health.py::test_readyz_reports_redis_degraded_not_down_when_unreachable` |
| 15.1 Static frontend at `/`, CSP | `app/main.py`, `app/core/security_headers.py` | `integration/test_frontend_and_headers.py` |
| 16.3 Secure headers | `app/core/security_headers.py` | `integration/test_frontend_and_headers.py` |
| 16.3 Unknown fields rejected on write models | `app/modules/identity/schemas.py` | `test_identity_auth.py::test_register_rejects_invalid_input[unknown-field]`, `test_identity_profile_and_admin.py::test_profile_updates_reject_unknown_fields` |
| 16.4 Structured logs with `request_id`, latency histogram | `app/core/logging.py`, `app/core/metrics.py` | `test_request_context.py`, `test_health.py::test_metrics_record_latency_by_route_template` |
| 0 item 6 / 18 item 12: no secrets in logs | services and messenger log ids and purposes only | `integration/test_identity_cli_and_logs.py::test_no_password_token_or_code_is_ever_logged`, `test_messaging.py::test_unreachable_smtp_is_provider_unavailable_and_logs_no_content` |
| 18 item 12: OTP expiry/attempts, refresh-token reuse; encrypted fields absent from responses and logs | identity and host services | `test_identity_otp_and_reset.py`, `test_identity_auth.py::test_reusing_a_rotated_refresh_token_revokes_the_whole_family`, `test_host_onboarding.py::test_host_f2_f4_f5_submission_stores_encrypted_values_and_returns_masks` |
| 7.2 Spatial indexes on `parking_spots.location` (geography and `::geometry`) | `alembic/versions/0003_hosts_and_listings.py` | `test_listings.py::test_spatial_indexes_exist_as_specified` |
| 16.3 Field encryption (Fernet, key rotation, masked responses) | `app/core/crypto.py`, `app/core/config.py` | `unit/test_crypto_storage_uploads.py` (field encryption section), `test_host_onboarding.py::test_host_f2_f4_f5_submission_stores_encrypted_values_and_returns_masks` |
| 16.3 / 2.3 Upload validation: type sniffing, size caps, random names | `app/core/uploads.py`, `app/core/storage.py` | `unit/test_crypto_storage_uploads.py`, `test_host_onboarding.py::test_host_r2_document_type_and_size_are_validated`, `test_listings.py::test_list_f3_photo_type_and_size_are_validated` |
| 16.3 Request body size limits in the error envelope | `app/core/body_limit.py` | `integration/test_body_limit.py` |
| 16.3 Object-level authorisation (hosts see only their own listings) | `listing/service.py` `_own_listing`, `host/service.py` `_own_host` | `test_listings.py::test_hosts_only_touch_their_own_listings`, `test_host_onboarding.py::test_host_r2_documents_are_private_random_named_and_owner_or_admin_only` |
| Appendix B: PostGIS + btree_gist enabled by the first migration | `alembic/versions/0001_baseline.py` | `integration/test_migrations.py` |
| 13 Redis geo cache degrades to the database | `geo/cache.py` | `test_geo_cache.py::test_search_works_without_redis`, `::test_failing_redis_is_retried_later_not_on_every_search`, `::test_every_redis_failure_is_a_bypass_never_an_error` |
| 14.3 `GET /config/public` | `app/core/public_config.py` (D30) | `integration/test_public_config.py` |
| 15.1 Address search through Nominatim, rate-capped, behind an interface | `geo/geocoding.py`, `geo/service.py` `find_places` (D29) | `integration/test_place_search.py` |
| 15.1 Vendored map libraries, no CDN | `frontend/vendor/` (F2) | `unit/test_frontend_files.py::test_vendored_files_match_their_recorded_hashes`, `test_frontend_and_headers.py::test_app_pages_and_map_library_are_served` |
| 15.1 CSP-safe pages, one entry module per page, no HTML from strings | `frontend/*.html`, `frontend/js/` | `unit/test_frontend_files.py::test_pages_work_under_the_content_security_policy`, `::test_scripts_never_build_html_from_strings_except_the_fixed_layout` |
| 15.1 Shared modules `api.js` (error envelope, `X-Search-Session`), `format.js`, `map.js`, `layout.js` | `frontend/js/` | Checked in the browser (search and listing pages) |
| 15.4 `search.html` and `listing.html` | `frontend/search.html`, `frontend/listing.html`, `js/pages/` (F2) | Checked in the browser at 1280 px and 360 px (no horizontal scroll), with no console errors |
| 16.1 Search latency measured | `scripts/bench_search.py` (D32) | README results |
| 16.3 Rate limits on search and place lookups | `geo/router.py` (D28) | `test_geo_search.py::test_search_is_rate_limited_per_ip`, `test_place_search.py::test_place_search_is_limited_per_ip`, `::test_place_lookups_upstream_are_limited_to_one_a_second` |
| 0 item 6: typed place text never logged | `geo/service.py` `find_places` | `test_place_search.py::test_typed_place_text_is_never_logged` |
| 21.1 Seed data (10,000 listings, idempotent) | `scripts/seed.py`, `make seed` (D31) | `integration/test_seed.py` |
