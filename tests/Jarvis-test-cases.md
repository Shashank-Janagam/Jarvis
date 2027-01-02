# Jarvis test cases

## Timed Windows checks

I replayed synthetic speech through Jarvis's microphone callback at normal speed with the Gemini connection simulated and no cloud transcript. Both apps started closed. Times are measured from the start of each recording.

| Spoken recording | Launch requested | Foreground verified | Recording ended |
|---|---:|---:|---:|
| Open Paint and search for something about space and astronomy | 1.35 s | 2.04 s | 4.12 s |
| Open Calculator and search for something about space and astronomy | 1.77 s | 2.13 s | 4.55 s |

Each timing comes from one successful run. The test stopped at window activation. It did not evaluate the requested search, microphone pickup or Gemini's performance. Earlier attempts launched apps but failed to verify focus. The passing runs followed fixes for Windows app identification and cancellation during continued speech.

## Indian English recognition checks

I used the Microsoft Ravi synthetic voice saying "Open [app] and tell me how to use it on my computer." Each final check started with a fresh decoder. These are positions in the recording where the recognizer identified the intended app, not launch times.

| App | First usable words | Recording length |
|---|---:|---:|
| Chrome | 1.15 s | 3.87 s |
| Notepad | 1.15 s | 3.97 s |
| Paint | 1.15 s | 3.86 s |
| WhatsApp | 1.41 s | 4.03 s |

An earlier run with a reused decoder missed Notepad. WhatsApp initially came through as "what's up," which the parser now handles in app requests. A live personal voice test remains outstanding.

## Automated checks

Run `python -B -m unittest discover -v` from this directory. The following 43 cases passed. The timed replays and synthetic voice checks above are separate. Most desktop interactions, notifications, GitHub responses and message sends use simulated data. The model selector case did not switch a live ChatGPT account. The packaged executable also passed its separate `--diag` speech loading and startup check.

### Spoken audio

[test_spoken_audio.py](test_spoken_audio.py)

| # | Expected result | Test |
|---:|---|---|
| 1 | Identify Paint with at least a second of synthesized speech remaining. | [`test_paint_is_identified_while_audio_is_still_coming_in`](test_spoken_audio.py#L13) |

### Streaming and early commands

[test_live_stream.py](test_live_stream.py)

| # | Expected result | Test |
|---:|---|---|
| 2 | During a slow tool call, send frames two seconds apart and deliver the verification image before the tool response. | [`test_slow_tool_streams_every_two_seconds`](test_live_stream.py#L87) |
| 3 | Drop a stale screen capture when a newer action result arrives. | [`test_superseded_frame_is_dropped`](test_live_stream.py#L97) |
| 4 | With continuous streaming off, send only the requested verification image. | [`test_on_demand_only`](test_live_stream.py#L117) |
| 5 | Recognize split fragments of "Open Chrome and find," focus once and skip a duplicate open. | [`test_focus_before_speech_end_and_skip_duplicate_open`](test_live_stream.py#L159) |
| 6 | Handle expanding transcripts for "Switch to Chrome then" and allow a fresh open if focus moves away. | [`test_expanding_speech_and_lost_focus`](test_live_stream.py#L165) |
| 7 | Cancel pending focus when "Open Chrome and" is followed by "actually wait." | [`test_correction_before_focus`](test_live_stream.py#L171) |
| 8 | Wait for the normal command path when the only words are "Open Chrome." | [`test_no_action_from_bare_name`](test_live_stream.py#L175) |
| 9 | Continue focusing Paint as more words arrive, then skip the duplicate cloud request. | [`test_local_action_survives_more_speech_and_late_cloud_text`](test_live_stream.py#L180) |
| 10 | Discard queued local audio when the microphone is muted. | [`test_mute_clears_pending_local_audio`](test_live_stream.py#L229) |
| 11 | Recognize "what's app," "what's up," "note pad" and Google Chrome in explicit commands. | [`test_local_name_variants`](test_live_stream.py#L238) |
| 12 | Prevent early launch of arbitrary commands, shell names and URLs. | [`test_only_known_apps_can_launch`](test_live_stream.py#L244) |
| 13 | Ignore quoted instructions, negations, unknown apps, web addresses and incomplete commands. | [`test_only_explicit_first_steps`](test_live_stream.py#L251) |
| 14 | Defer on changed focus, incorrect process, ambiguous windows, recent input or failed activation. | [`test_skip_unsafe_or_unverified_focus`](test_live_stream.py#L257) |

### Navigation, verification and monitoring

[test_jarvis_navigation.py](test_jarvis_navigation.py)

| # | Expected result | Test |
|---:|---|---|
| 15 | Find Astra in a long menu using hover and scroll, then retain the verified path. | [`test_hidden_menu`](test_jarvis_navigation.py#L42) |
| 16 | Reject a completion claim if verification fails. | [`test_false_success`](test_jarvis_navigation.py#L57) |
| 17 | Avoid acting when the foreground window changes during planning. | [`test_changed_window`](test_jarvis_navigation.py#L63) |
| 18 | Reveal a hidden Archive reports item and verify the result. | [`test_hidden_target_reveal_then_verify`](test_jarvis_navigation.py#L71) |
| 19 | Try another pane when scrolling the first pane makes no progress. | [`test_navigation_changes_pane_when_stuck`](test_jarvis_navigation.py#L83) |
| 20 | Close only the menu Jarvis opened during exploration. | [`test_backtrack_only_own_menu`](test_jarvis_navigation.py#L94) |
| 21 | Stop when "Open Alex" is ambiguous. | [`test_ambiguous_is_not_an_exploration_request`](test_jarvis_navigation.py#L104) |
| 22 | Scroll a custom pane and inspect the resulting controls again. | [`test_custom_pane_scroll_and_rediscovery`](test_jarvis_navigation.py#L112) |
| 23 | Avoid unrelated Delete, Send and Buy actions during exploration. | [`test_fallback_avoids_unrelated_actions`](test_jarvis_navigation.py#L122) |
| 24 | Prevent repeated clicks on an unchanged target. | [`test_repeat`](test_jarvis_navigation.py#L128) |
| 25 | Reject disabled controls or controls that moved. | [`test_disabled_and_moved`](test_jarvis_navigation.py#L133) |
| 26 | Monitor multiple conditions, avoid duplicate notices and stop remaining watches. | [`test_watch`](test_jarvis_navigation.py#L140) |
| 27 | Match a new notification by sender and message. | [`test_new_notification_sender_and_message`](test_jarvis_navigation.py#L151) |
| 28 | Ignore a sender name found only in the message body. | [`test_notification_avoids_message_body_as_sender`](test_jarvis_navigation.py#L170) |
| 29 | Catch a notification arriving between registration and the first poll. | [`test_notification_between_registration_and_first_poll`](test_jarvis_navigation.py#L178) |
| 30 | On a GitHub Actions success notification, request one simulated note to Sai Teja. | [`test_github_success_sends_note_once`](test_jarvis_navigation.py#L191) |
| 31 | Report a failed send accurately. | [`test_watch_does_not_claim_failed_send`](test_jarvis_navigation.py#L222) |
| 32 | Require the necessary recipient and message fields. | [`test_watch_requires_exact_note_fields`](test_jarvis_navigation.py#L234) |
| 33 | Ignore existing successful runs and react once to a new successful run. | [`test_direct_github_run_baseline_then_send`](test_jarvis_navigation.py#L245) |
| 34 | Check repository, branch and actual success before acting. | [`test_github_requires_repository_and_real_success`](test_jarvis_navigation.py#L275) |
| 35 | Queue a monitoring action until the active goal finishes. | [`test_action_queue`](test_jarvis_navigation.py#L286) |
| 36 | Prepare reusable UI labels from partial speech without interacting with the desktop. | [`test_prep`](test_jarvis_navigation.py#L303) |
| 37 | Navigate the simulated model selector through its parent menu to GPT-6.3 Astra. | [`test_model_path`](test_jarvis_navigation.py#L315) |
| 38 | Require evidence of selection beyond a visible model entry. | [`test_require_selected_value`](test_jarvis_navigation.py#L329) |
| 39 | Handle an unverified action and a cancellation during planning. | [`test_unverified_action_and_cancel`](test_jarvis_navigation.py#L337) |
| 40 | Check that monitoring, hover and goal tools are declared exactly once. | [`test_live_tool_schema`](test_jarvis_navigation.py#L347) |

### Image text

[test_image_text.py](test_image_text.py)

| # | Expected result | Test |
|---:|---|---|
| 41 | Use Windows OCR to read BUILD SUCCESS from a generated thumbnail and locate the text. | [`test_cropped_thumbnail_ocr_and_coordinates`](test_image_text.py#L19) |
| 42 | Reject inverted crop coordinates and report no text for a blank crop. | [`test_invalid_region_and_empty_image`](test_image_text.py#L30) |
| 43 | Check image-reading tool registration, screen options and read-only execution. | [`test_tool_and_read_only_schema`](test_image_text.py#L40) |
