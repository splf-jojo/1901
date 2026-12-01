# Responsible AI statement

**Data and privacy**

The system accepts a file selected by its operator or a camera the operator explicitly enables in the browser. It runs inference on localhost. The application has no cloud inference or account. The original photo file stays in the current browser tab unless the operator chooses to keep a copy. A downscaled sample goes to the local inference server. Temporary video uploads use a server session directory. Normal server shutdown removes it. Durable copies remain under data/uploads after explicit opt-in. Live frames are sampled for inference. Optional motorcycle event snapshots stay in the current browser tab. The Person camera test never retains event snapshots. The shipped public examples use licensed stock footage and are identified in data/parking_fixtures.json. The live camera wall stores each event's snapshot, cropped thumbnail and a clip of about ten seconds on this computer, and deletes them after a retention period of 1 to 30 days (7 by default). Operators can delete an event and its evidence at any time. Stream addresses and their passwords stay in data/cameras.json, which is excluded from version control, and the browser only receives them with the password masked. The server accepts requests only from its own pages on this computer. The export contains detection and review metadata. It contains no media, biometric identifiers or personal upload filenames.

Use the fixtures, a synthetic camera or a permissioned recording for course demonstrations. Get consent before recording live testers or their media, explain that it is course evidence, and allow withdrawal. The reported verification used stock footage and a synthetic device. It included no external human testers or campus camera data.

**Bias and limitations**

The model uses the broad COCO motorcycle category. Small, occluded or unusual scooters and mopeds can be underrepresented or missed. The controlled low-light clip caused 117 of 117 sampled frames to abstain, while the matched light version caused none to abstain. That is measured sensitivity to one lighting change. Camera perspective, crowding and unusual devices need further labelled testing. The current evidence cannot establish performance across vehicle types, sites or conditions. See validation.json and VALIDATION.md.

**Error handling and honesty**

The monitor displays Low visibility when average grayscale brightness falls below its threshold. The wall also reports a lost or stalled feed, a camera without a zone, and sampling too slow for reliable timing. When the picture stops changing it shows Picture unchanged, and events raised in that state carry a warning, because a frozen feed cannot be told apart from a parked vehicle. It needs a valid zone, a time sequence and enough observations of a single stationary candidate to add a review event. A photo can show a detection in the zone. If there are no detections or events, the operator cannot infer a clear walkway. Short gaps cannot add time, while longer gaps reset the track. The app displays input and camera errors and keeps source selection available.

**Human oversight**

The operator sets the zone, dwell duration and model-score threshold. The alert shows a box, event time, overlap and score. Recorded sources can be reviewed at the event frame. The operator can confirm a candidate when a replay frame or snapshot is available and can dismiss a candidate without retaining an image. Optional live snapshots support review when consent permits capture. The model's score and the 15% overlap are evidence about the detection and projected zone. Both require visual judgment before an obstruction conclusion.

**Prohibited and unsuitable uses**

The project is for campus facility review and course demonstration. Do not use it for automatic penalties, access decisions, discipline, safety-critical alarms, or identifying or tracking individuals. The Person camera mode tests dwell with short-lived anonymous box matching. It produces clearly labelled test events and stores no frames, names, or biometric identities. Use it with consenting test participants in a controlled setting. Practical deployment requires permission for camera placement, a retention policy and representative validation agreed by the university.
