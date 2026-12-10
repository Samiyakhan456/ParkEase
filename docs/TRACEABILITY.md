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
| LIST-R3 | Inactive listings take no new bookings | `listing/service.py` `deactivate`, `_is_live`, `lock_for_booking`, `bookable_spot` | `::test_list_r2_only_active_approved_listings_of_good_hosts_are_public`, `integration/test_bookings.py::test_listings_that_are_not_live_cannot_be_quoted_or_booked_LIST_R3`, `test_booking_rules.py::test_deactivation_honours_existing_bookings_by_default_LIST_R4` |
| LIST-R4 | Existing bookings honoured; `cancel_existing` option | `listing/service.py` `deactivate`, `booking/handlers.py`, `booking/service.py` `cancel_for_listing` (D44) | `integration/test_booking_rules.py::test_deactivation_honours_existing_bookings_by_default_LIST_R4`, `::test_cancel_existing_cancels_unstarted_bookings_with_a_full_refund_LIST_R4`, `test_worker.py::test_listing_deactivation_reaches_the_booking_module_LIST_R4` |
| LIST-R5 | Price changes never alter confirmed bookings | `booking/service.py` `_snapshot` (`pricing_snapshot`, D35) | `test_booking_rules.py::test_price_changes_leave_existing_bookings_unchanged_LIST_R5` |
| LIST-R6 | Capacity not below booked slots (`CAPACITY_CONFLICT`) | `listing/service.py` `update_listing`, `booking/service.py` `highest_booked_slot` (D33, D41) | `test_booking_rules.py::test_capacity_cannot_drop_below_a_booked_slot_LIST_R6`, `::test_capacity_check_counts_parked_cars_but_not_ended_or_lapsed_bookings_LIST_R6` |
| LIST-R7 | Create/update/activate/deactivate/moderate audited | `listing/service.py` `_record` | `::test_list_f1_new_listing_is_audited_and_announced`, `::test_list_f9_activate_and_deactivate_are_idempotent_and_audited`, `::test_list_r2_every_moderation_transition` |
| AVAIL-F1 | Host-configurable availability | `app/modules/availability/` (service, router) | `integration/test_availability.py` (whole file) |
| AVAIL-F2 | Weekly opening hours | `availability/service.py` `WeeklyHours`, `put_rules`, `get_rules` (D34) | `test_availability.py::test_hours_default_to_open_around_the_clock_and_can_be_replaced_AVAIL_F2`, `::test_bad_rules_are_refused`, `unit/test_availability_hours.py` |
| AVAIL-F3 | Blocked dates and periods | `availability/service.py` `add_block`, `list_blocks`, `delete_block` | `test_availability.py::test_blocks_close_a_period_until_removed_AVAIL_F3`, `::test_block_times_are_checked` |
| AVAIL-F4 | Real-time availability checks | `booking/service.py` `availability`, `_next_free_windows`, `quote` (D42) | `test_availability.py::test_availability_counts_free_spaces_AVAIL_F4`, `::test_next_free_windows_skip_full_closed_and_blocked_periods_AVAIL_F4`, `::test_availability_reports_closed_windows`, `::test_availability_checks_its_window_and_listing` |
| AVAIL-F5 | Capacity as numbered slots (7.4) | `booking/service.py` `_reserve`, `_busy_slots` | `test_bookings.py::test_booking_reserves_a_slot_and_holds_it_for_ten_minutes_BOOK_F1_F4`, `test_booking_concurrency.py::test_parallel_bookings_fill_exactly_the_capacity_AVAIL_R3_BOOK_R5` |
| AVAIL-F6 | Temporary hold with `reserved_until` | `booking/service.py` `_reserve` (D39) | `test_bookings.py::test_booking_reserves_a_slot_and_holds_it_for_ten_minutes_BOOK_F1_F4` |
| AVAIL-R1 | No double booking (exclusion constraint) | `booking/models.py` `bookings_no_overlap`, migration `0005` | `test_bookings.py::test_full_listing_answers_no_availability_and_records_the_conflict_AVAIL_R1`, `test_booking_state_machine.py::test_a_released_booking_frees_its_slot_at_once` |
| AVAIL-R2 | Availability checked inside the booking transaction | `booking/service.py` `_reserve` (`closed_reason`, busy slots) | `test_availability.py::test_bookings_must_fit_the_opening_hours_AVAIL_R2` |
| AVAIL-R3 | Concurrent requests handled safely (section 10) | `booking/service.py` `_reserve` (FOR SHARE, savepoint per slot, 23P01) | `integration/test_booking_concurrency.py` (all four tests) |
| AVAIL-R4 | Expired holds release inventory | `booking/service.py` `expire_holds`, `_expire_lapsed_holds`, `_holds_inventory`; `app/worker.py` `build_jobs` (D39) | `test_bookings.py::test_a_lapsed_hold_never_blocks_a_new_booking_AVAIL_R4`, `test_availability.py::test_lapsed_holds_do_not_stop_an_hours_change_AVAIL_R4`, `test_booking_concurrency.py::test_bookings_racing_the_expiry_job_never_double_book_AVAIL_R4`, `test_worker.py::test_the_running_worker_expires_lapsed_holds_AVAIL_R4` |
| AVAIL-R5 | Availability changes respect existing bookings (`AVAILABILITY_CONFLICT`) | `availability/service.py` `put_rules`, `add_block`; `booking/service.py` `holding_windows` (D41) | `test_availability.py::test_hours_cannot_shut_out_existing_bookings_AVAIL_R5`, `::test_blocks_cannot_cover_existing_bookings_AVAIL_R5` |
| BOOK-F1 | Create booking | `booking/service.py` `create_booking`, `router.py` `POST /bookings` | `test_bookings.py::test_booking_reserves_a_slot_and_holds_it_for_ten_minutes_BOOK_F1_F4` |
| BOOK-F2 | Select start and end time | `booking/pricing.py` `check_window`; listing page panel (F3) | `unit/test_pricing.py::test_valid_windows_pass_BOOK_R2`, `::test_invalid_windows_are_refused_BOOK_R3`; panel checked in the browser |
| BOOK-F3 | Estimated price (quote and inside creation) | `booking/pricing.py` `price`, `service.py` `quote`, `POST /bookings/quote` | `test_bookings.py::test_quote_prices_the_window_and_shows_the_terms_BOOK_F3`, `::test_quote_equals_the_booked_amount_BOOK_F3`, `unit/test_pricing.py` |
| BOOK-F4 | Reserve inventory | `booking/service.py` `_reserve` | `test_bookings.py::test_booking_reserves_a_slot_and_holds_it_for_ten_minutes_BOOK_F1_F4` |
| BOOK-F5 | Confirm after successful payment | Transition `PENDING -> CONFIRMED` in `booking/service.py` `transition`; the payment that triggers it comes in Gate 5 (D40) | `test_booking_state_machine.py::test_every_status_pair_BOOK_R8[PENDING->CONFIRMED]` |
| BOOK-F6 | Cancel booking | `booking/service.py` `cancel_booking`, `refund_for` | `test_bookings.py::test_driver_cancels_an_unpaid_booking_and_frees_the_slot_BOOK_F6`, `test_booking_concurrency.py::test_bookings_racing_a_cancellation_never_double_book_BOOK_F6` |
| BOOK-F7 | Booking details | `booking/service.py` `get_booking`, `GET /bookings/{id}` | `test_bookings.py::test_drivers_see_only_their_own_bookings` |
| BOOK-F8 | Booking history (driver; host view D43) | `booking/service.py` `list_my_bookings`, `list_host_bookings` | `test_bookings.py::test_drivers_see_only_their_own_bookings`, `::test_hosts_see_the_bookings_of_their_listings_without_driver_details` |
| BOOK-F9 | Booking status | `status` in every booking response; `GET /bookings?status=` | `test_bookings.py::test_drivers_see_only_their_own_bookings` |
| BOOK-F10 | Booking expiration | `booking/service.py` `expire_holds`, `app/core/jobs.py`, `app/worker.py` (D39) | `test_bookings.py::test_the_worker_expires_lapsed_holds_BOOK_F10`, `test_worker.py::test_the_worker_schedules_reservation_expiry_BOOK_F10`, `::test_periodic_jobs_run_on_their_interval_and_survive_errors` |
| BOOK-R1 | Only the Booking module changes booking state | `app/modules/booking/`; import contracts (6.2) | `architecture/test_boundaries.py::test_only_the_booking_module_changes_bookings_BOOK_R1` |
| BOOK-R2 | Valid start and end | `booking/pricing.py` `check_window`, schemas (`UtcDatetime`) | `test_bookings.py::test_quote_and_booking_validate_the_request_BOOK_R2`, `unit/test_pricing.py::test_valid_windows_pass_BOOK_R2` |
| BOOK-R3 | End after start (also a CHECK), not in the past, duration limits | `booking/pricing.py`, `booking/models.py` `time_range` (D35) | `unit/test_pricing.py::test_invalid_windows_are_refused_BOOK_R3`, `::test_too_long_for_the_booking_type`, `::test_monthly_needs_whole_calendar_months` |
| BOOK-R4 | Confirmation needs payment authorisation or capture | Not implemented: payments arrive in Gate 5 (D40) | - |
| BOOK-R5 | Inventory reserved atomically | `booking/service.py` `create_booking` (one transaction, section 10) | `test_booking_concurrency.py::test_parallel_bookings_fill_exactly_the_capacity_AVAIL_R3_BOOK_R5` |
| BOOK-R6 | Failed payments never create confirmed bookings | Not implemented: payments arrive in Gate 5 (D40); `PENDING -> FAILED` exists | - |
| BOOK-R7 | Refunds follow the snapshotted cancellation policy | `booking/service.py` `refund_for`, `_snapshot` (D35) | `test_booking_rules.py::test_cancellation_refunds_at_each_policy_boundary_BOOK_R7`, `::test_policy_changes_do_not_touch_existing_bookings_BOOK_R7` |
| BOOK-R8 | Transitions validated against one table (`INVALID_TRANSITION`) | `booking/service.py` `TRANSITIONS`, `transition` | `integration/test_booking_state_machine.py::test_the_code_table_is_the_spec_table_BOOK_R8`, `::test_every_status_pair_BOOK_R8` (all 49 pairs) |
| BOOK-R9 | Every transition recorded (history; audit for people acting) | `booking/service.py` `transition`; migration `0005` append-only trigger | `test_booking_rules.py::test_status_history_is_append_only_BOOK_R9`, `test_bookings.py::test_admins_cancel_any_booking_with_a_reason_BOOK_R9` |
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
| GEO-F10 | Availability filter (`start`, `end`) | `geo/service.py` `_window`, `_available_among`; `listing/service.py` `live_spot_capacities`; `booking/service.py` `available_spot_ids` (D42) | `integration/test_geo_availability.py` (`::test_a_window_hides_full_closed_and_blocked_listings_GEO_F10`, `::test_the_window_keeps_the_other_filters_and_is_logged_GEO_F10`, `::test_bad_windows_are_refused_GEO_F10`, `::test_search_and_booking_agree_on_random_data_GEO_F10`) |
| GEO-F11 | Distance ranking (`ST_Distance`, metres) | `find_live_spots` | `::test_geo_f11_results_are_nearest_first`, `::test_geo_distances_match_known_landmarks` |
| GEO-F12 | Price ranking | `find_live_spots` (D25) | `::test_geo_f12_price_sort_is_cheapest_first_then_nearest` |
| GEO (search requirements) | Only live listings; pagination; current prices | `listing/service.py` `_live_conditions`, `host/service.py` `host_ids_hiding_listings` | `::test_geo_search_shows_listings_only_of_hosts_in_good_standing_LIST_R2`, `::test_geo_search_excludes_listings_that_are_off_or_not_approved_LIST_R2`, `::test_hidden_hosts_are_exactly_those_whose_listings_may_not_stay_live`, `::test_pagination_walks_every_result_once`, `::test_results_carry_what_a_card_shows_and_nothing_private` |
| GEO-R1 | Cache by geohash cell and filters, invalidated by version counters, re-validated | `app/modules/geo/cache.py`, `geo/service.py` `_cached_candidates`, `geo/handlers.py`, `geo/geohash.py` (D26) | `integration/test_geo_cache.py` (`::test_geo_r1_repeat_searches_in_one_cell_hit_the_cache`, `::test_geo_r1_cached_candidates_are_rechecked_against_the_database`, `::test_geo_r1_listing_events_make_cached_lists_stale`, `::test_geo_r1_cached_and_uncached_searches_always_agree`, `::test_search_works_without_redis`), `unit/test_geohash.py::test_candidate_circle_holds_everything_any_searcher_in_the_cell_can_find_GEO_R1` |
| GEO-R2 | A `search_events` row per search with the session id | `geo/models.py` `SearchEvent`, `geo/service.py` `_record`, migration `0004` (D27) | `::test_geo_r2_each_search_writes_a_search_event`, `::test_geo_r2_later_pages_and_bad_session_headers` |

Not implemented yet, by design: the risk flag raised on refresh-token reuse (the event is
published; the Risk module consumes it in Gate 8), email verification (no endpoint in the
spec), and BOOK-R4, BOOK-R6 and the payment parts of BOOK-F5/F6, which need payments
(Gate 5). Search results with a time window are never cached as such: the cache holds
candidates only, and free spaces are always read from the database (D26, D42).
Gate 2's exit criterion, host to verified to active listing end to end, is
`integration/test_gate2_end_to_end.py::test_g2_host_verified_active_listing_flow`.
Gate 3's exit criterion: the geo tests above pass, and search p95 is measured with
`scripts/bench_search.py` (results in the README, D32).
Gate 4's exit criteria: the 100-parallel concurrency test
(`integration/test_booking_concurrency.py`, results in the README) and the state-machine
tests (`integration/test_booking_state_machine.py`) pass.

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
| 14.3 `GET /config/public` (with booking limits and terms from Gate 4) | `app/core/public_config.py` (D30, D37) | `integration/test_public_config.py` |
| 7 `platform_config` with code defaults | `app/core/platform_config.py`, migration `0005` (D37) | `test_public_config.py::test_public_booking_terms_follow_platform_config`, `test_booking_rules.py::test_policy_changes_do_not_touch_existing_bookings_BOOK_R7` |
| 10 Booking algorithm and the 100-parallel test (18 item 1) | `booking/service.py` `create_booking`, `_reserve` | `integration/test_booking_concurrency.py` |
| 10 `BOOKING_CONFLICT` analytics row | `app/core/analytics.py`, `booking/service.py` `create_booking` | `test_bookings.py::test_full_listing_answers_no_availability_and_records_the_conflict_AVAIL_R1` |
| 13 / 18 item 11 Idempotency keys | `app/core/idempotency.py`, `booking/service.py` `create_booking` (D38) | `test_bookings.py` (idempotency section), `test_booking_concurrency.py::test_parallel_retries_with_one_key_make_one_booking` |
| 13 / 18 item 10 Booking without Redis | booking path uses no Redis except the rate limiter's fallback | `test_booking_rules.py::test_booking_works_without_redis` |
| 6.4 Periodic jobs in the worker | `app/core/jobs.py`, `app/worker.py` `build_jobs` | `test_worker.py::test_periodic_jobs_run_on_their_interval_and_survive_errors`, `::test_the_running_worker_expires_lapsed_holds_AVAIL_R4` |
| 16.3 Rate limits on quotes, bookings and availability | `booking/router.py`, `availability/router.py` (D36) | `test_bookings.py::test_bookings_and_quotes_are_rate_limited`; the limiter itself: `integration/test_rate_limit.py` |
| 16.3 Object-level authorisation for bookings and availability | `booking/service.py` `_visible_booking`, `listing/service.py` `lock_own_listing` | `test_bookings.py::test_drivers_see_only_their_own_bookings`, `test_availability.py::test_only_the_owner_manages_availability` |
| 15.4 Listing booking panel and search time window | `frontend/js/booking-panel.js`, `js/time.js`, `js/pages/search.js` (F3) | Checked in the browser at 1280 px and 360 px; `unit/test_frontend_files.py` |
| 15.1 Address search through Nominatim, rate-capped, behind an interface | `geo/geocoding.py`, `geo/service.py` `find_places` (D29) | `integration/test_place_search.py` |
| 15.1 Vendored map libraries, no CDN | `frontend/vendor/` (F2) | `unit/test_frontend_files.py::test_vendored_files_match_their_recorded_hashes`, `test_frontend_and_headers.py::test_app_pages_and_map_library_are_served` |
| 15.1 CSP-safe pages, one entry module per page, no HTML from strings | `frontend/*.html`, `frontend/js/` | `unit/test_frontend_files.py::test_pages_work_under_the_content_security_policy`, `::test_scripts_never_build_html_from_strings_except_the_fixed_layout` |
| 15.1 Shared modules `api.js` (error envelope, `X-Search-Session`), `format.js`, `map.js`, `layout.js` | `frontend/js/` | Checked in the browser (search and listing pages) |
| 15.4 `search.html` and `listing.html` | `frontend/search.html`, `frontend/listing.html`, `js/pages/` (F2) | Checked in the browser at 1280 px and 360 px (no horizontal scroll), with no console errors |
| 16.1 Search latency measured | `scripts/bench_search.py` (D32) | README results |
| 16.3 Rate limits on search and place lookups | `geo/router.py` (D28) | `test_geo_search.py::test_search_is_rate_limited_per_ip`, `test_place_search.py::test_place_search_is_limited_per_ip`, `::test_place_lookups_upstream_are_limited_to_one_a_second` |
| 0 item 6: typed place text never logged | `geo/service.py` `find_places` | `test_place_search.py::test_typed_place_text_is_never_logged` |
| 21.1 Seed data (10,000 listings, idempotent) | `scripts/seed.py`, `make seed` (D31) | `integration/test_seed.py` |
