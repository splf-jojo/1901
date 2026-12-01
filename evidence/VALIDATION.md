# Validation and interpretation

The system combines the fixed-camera problem and traceable evidence from the Week 7 presentation with the Week 5 interpretation rules, the Week 11 operator workflow, and the Week 12 handling of uncertainty. The Week 14 format begins with the working application. Demo.mp4 records the application in use and can serve as supporting evidence if the room setup fails.

**Method**

Replay of three fixed-view clips at 10 samples per second. YOLOX-s on an RTX 4050 Laptop GPU through ONNX Runtime DirectML. Class motorcycle, model-score threshold .35, box overlap at least 15%, and five seconds stationary. The evaluator calls the same quality gate, detector, zone geometry and tracking rule used by the app. Results and clip hashes are in validation.json. Clip provenance and transforms are in ../data/parking_fixtures.json.

| Input | Sampled frames | With candidate in zone | Abstained | Events | Backend p50 / p95 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Staged stop | 97 | 67 | 0 | 1 | 20.79 / 33.53 ms |
| Passing traffic | 145 | 66 | 0 | 0 | 15.76 / 16.66 ms |
| Low-light test | 117 | 0 evaluated | 117 | 0 | No usable samples |

Timings cover the quality check and detector path including preprocessing and postprocessing. Browser transfer, video decode, tracking and drawing are outside the timed portion.

**Interpretation**

The staged test holds the entire source frame for six seconds. It generated one review event at clip time 6.20 seconds, after 5.00 seconds of observed stationary presence. The triggering detection had a model score of .818. This check verifies timing and event creation in a controlled input. The unmodified clip had 66 sampled frames with candidates in the zone and a maximum stationary dwell of .12 seconds at the 10 Hz sample rate. It generated zero events. This comparison shows why a zone hit alone is insufficient for a parking review.

The original eight-second hold of the same frame became unusable in 117/117 samples after controlled darkening. The visibility guard stopped timing and displayed **Low visibility**. Zero events in that case means the app abstained. Small or occluded objects in a frame that clears the check can still be missed. These three linked cases support workflow verification. They cannot establish campus accuracy, subgroup fairness, or natural-night performance.

**Failure handling**

| Failure | Observable behavior | Recovery |
| --- | --- | --- |
| Missing or degenerate zone | Set zone. Detection boxes can still appear, but timing stays off. | Draw at least three distinct points around the restricted area. |
| Darkened scene | Low visibility. The active countdown resets. | Review a brighter recording or move the camera. |
| Seek, source switch or missing observations | Timing restarts when the input changes or the gap is too long. A brief missing interval does not add dwell. | Check continuous footage around a candidate. |
| Invalid file or camera access failure | Media or camera unavailable. Source control remains available. | Select a supported file, restore camera permission or use a bundled clip. |
| Frozen feed with advancing timestamps | Repeated frames can mimic stationary presence. The staged stop exercises this same rule. | Check for normal motion elsewhere in the scene and verify the camera feed. |
| Small object, occlusion or category mismatch | A candidate can be missed despite a usable image. | Inspect original footage. Test more verified camera viewpoints before relying on results. |

**Live slot**

Start the installed application before the slot and open it on localhost. Show **Staged stop**, open the alert, inspect its score and overlap, then confirm or dismiss and export. Open **Passing traffic** and **Low-light test** to show the two non-alert outcomes. Upload data/stop_photo.jpg and draw its zone to demonstrate why a single frame cannot measure dwell. Point to **Settings** to explain the score threshold and privacy choices. Keep the remaining time for questions.

**Defence**

The Person camera test was checked in Edge using a synthetic camera feed and the real detector. Its test event appeared after the selected three-second dwell and exported the person class without a snapshot.

A box is evidence of a model candidate. Its score describes model confidence for the object class. Estimating obstruction requires a separate scene judgment. Independently, the overlap is the area of the clipped polygon within the box divided by box area. A track accumulates media time only while its box remains sufficiently stable and intersects the zone. The app needs at least three observations. Motion, leaving the zone or a long evidence gap clears the current episode. An event is a review candidate, while the operator records the interpretation.
