# Campus Obstruction Monitor

AIE1901 Week 14 project. The app helps university staff review possible access-route obstructions from fixed outdoor cameras. **Wall** watches up to 16 cameras at once, **Review** is the queue of events waiting for a human decision, **Cameras** sets up each feed and its zone, and **Analyze file** checks a single photo, recording or browser camera. The three included cases open directly from **Source** on Analyze file.

**Requirements**

- 64-bit Windows 10 or 11, Python 3.12 or 3.13 with the Python Launcher, and Microsoft Edge or Chrome. First-time installation needs internet access to download the pinned Python dependencies.
- DirectX 12 GPU for the normal start. The included model was tested on an NVIDIA GeForce RTX 4050 Laptop GPU through DirectML. Edge and Chrome request permission for camera access.
- Node.js is needed only for the reproducible checks below.

**Install and launch**

Clone this repository or extract GitHub's **Download ZIP**. Run start.cmd and open <http://127.0.0.1:7860/wall>. The launcher creates .venv and installs dependencies on first use. The model and demo clips ship with the source. Stop the server with Ctrl+C. Use start.cmd --port 7861 when the default port is already in use. Use start.cmd --cpu for an explicit CPU run if the computer has no usable DirectML adapter. The first CPU start still installs the pinned Windows package set. CPU inference can leave larger gaps between observations; on CPU the wall supports only a few cameras. Use start.cmd --no-cameras to run only Analyze file.

**Operate**

1. Open **Source** and choose a preset, a photo, a video or **Camera**. Selecting a preset restores its evaluation zone, dwell and confidence. Uploaded sources and the camera each keep a separate zone during the session.
2. Choose **Draw zone**. Left-click the polygon vertices in order. Right-click or Backspace removes the last vertex. Choose **Done** to apply it. **Clear** removes the current zone. The selected file pauses during editing when it was playing.
3. Choose a 3, 5 or 10 second dwell threshold. **Settings** exposes the detection-confidence threshold and preview classes. Motorcycle mode generates parking-review events and uses the broader model class as a scooter or moped proxy. To test the timer without a scooter, choose Camera, open Settings, select Person and draw a zone. The test events appear as Camera · Person and contain no snapshots.
4. Yellow boxes time stationary candidates inside the zone. The five-second default requires the same candidate in at least three observations. Red marks an event for review. A photo can show a candidate in the zone. Use data/stop_photo.jpg to try it. Video or a camera feed supplies elapsed evidence for events.
5. Select an event to inspect its evidence. A recorded clip jumps to the event timestamp. Confirmation requires a replayed frame or an enabled snapshot. **Confirm** and **Dismiss** record a human decision in this session. **Export** downloads JSON containing time, dwell, model score, zone coordinates, overlap and review state.

**Live camera wall**

On first start the app copies data/cameras.example.json to data/cameras.json. It defines nine demonstration cameras. Eight loop the bundled clips in real time and carry a **Test clip** label; Car park B points at an RTSP address that is offline on purpose, to show how the wall reports a lost feed. Replace them under **Cameras** with real feeds.

1. **Cameras**: choose **Add camera**, enter a name and an rtsp:// or http:// stream address (for example rtsp://user:password@192.168.1.20:554/stream1), and choose **Test connection**. Click the picture to place the zone corners, choose dwell, samples per second and confidence, then **Save**. The page never shows a saved password again.
2. **Wall**: each tile shows the live picture, the zone, detection boxes and a timer while a candidate is stationary. A red border means an event is waiting for review. Badges report Offline, No signal, Low visibility, No zone, Picture unchanged and Slow sampling. **Needs attention first** puts those cameras at the top. Press 1–9 or click a tile for a large view with its recent events. **Sound** and **Desktop alerts** announce new events. F toggles full screen.
3. **Review**: events arrive here with a snapshot, a cropped thumbnail and a clip of the seconds before and after. Confirm (C), dismiss (D), undo (U), add a note (N) and move with J and K. **Export** writes the events shown as CSV or JSON.

**Picture unchanged** appears when fewer than 2% of sampled pixels change between frames for two seconds. A frozen feed and a perfectly still scene look the same to the detector, so the review page warns before an event raised during such a period is confirmed. The bundled Staged stop clip triggers this warning because it repeats one frame.

The server samples every camera itself, so monitoring continues while no page is open. One detector serves all cameras; at about 16 ms per frame on an RTX 3070 Laptop GPU, nine cameras at four samples per second use about half of it. The top bar shows the load.

**Real cameras for testing**

Each camera has a **Detect** setting: motorcycles and scooters (the default), bicycles, cars or people. People is the easiest way to test a live camera at home: stand in the zone for longer than the dwell time.

*A phone as a camera.* The phone and this computer must be on the same Wi-Fi. Campus Wi-Fi often blocks devices from reaching each other; if the connection test fails, turn on Windows **Mobile hotspot** and connect the phone to it.

- Any phone, no app (iPhone or Android): start the monitor with start.cmd --phone. Under **Cameras** add a camera, choose **Phone** as the source and save; the editor shows an address such as https://10.31.64.13:7871/phone and a 6-digit pairing code. Open the address in Safari or Chrome on the phone. The browser warns that the connection is not private, because the certificate was made by this computer; choose Show Details and visit the website. Enter the code, choose **Connect**, then **Start camera**, and keep the page open with the screen on. When Windows asks whether Python may use the network, allow it on private networks. This listener serves only the phone page and accepts frames only with a valid code; it pauses pairing after 20 wrong codes in a minute. The console itself stays on 127.0.0.1.
- Android: install **IP Webcam** (free), choose **Start server** and note the address it shows, such as 192.168.1.23:8080. Under **Cameras** add rtsp://192.168.1.23:8080/h264_ulaw.sdp, or http://192.168.1.23:8080/video if RTSP does not connect.
- iPhone or Android: install **Larix Broadcaster** (free) and run **MediaMTX** (a free RTSP server, one .exe from github.com/bluenviron/mediamtx/releases) on this computer, allowing it through Windows Firewall when asked. In Larix add the connection rtsp://THIS-COMPUTER-IP:8554/phone and start streaming; under **Cameras** add rtsp://127.0.0.1:8554/phone. THIS-COMPUTER-IP comes from ipconfig.

*Public traffic cameras.* Caltrans, California's transport department, publishes live video from many of its freeway cameras as open data. Their servers are in the United States. When Windows has a proxy set (Settings › Network & internet › Proxy), the monitor sends internet streams through it, as the browser does; start.cmd --no-system-proxy turns this off. With the monitor running:

```powershell
.\.venv\Scripts\python.exe tools/public_cameras.py --list --district 7
.\.venv\Scripts\python.exe tools/public_cameras.py --add 3 --district 7
```

District 7 is Los Angeles and 4 is the San Francisco Bay Area. The tool skips cameras that are out of service or only publish still pictures, tests each stream and adds those that work, set to detect cars with a 10 second dwell. Draw a zone for each under **Cameras**, for example on the hard shoulder. A single stream address from the Caltrans list at cwwp2.dot.ca.gov/vm/streamlist.htm can also be pasted into **Stream address** directly. These streams (HLS) arrive in chunks of a few seconds; Caltrans uses 17 second chunks. The monitor downloads them itself over one kept-alive connection, retries a failed chunk for most of its length, keeps one spare chunk buffered and plays the video back at its own timestamps, so short connection drops do not freeze the picture. The tile shows **Buffering** while the first chunks arrive and **Connection unstable** when downloads are being retried. Expect the picture to run 30 to 60 seconds behind real time.

**Inputs and storage**

JPG, JPEG, PNG and WebP up to 15 MB and 20 megapixels. MP4, WebM, MOV, AVI and MKV up to 200 MB and 20 megapixels per decoded frame. The app converts incompatible video formats locally. Conversion has a three-minute timeout. Camera access uses the browser's local webcam flow.

The original photo file stays in the browser tab by default. The browser sends a downscaled sample to localhost for inference. The server keeps temporary video uploads until it shuts down normally. For durable copies, turn on **Keep uploads on this device** before upload. To remove those copies, stop the app and remove the corresponding folders inside data/uploads. Camera frames use a transient sampling canvas and local inference. The canvas is overwritten during capture. On Analyze file, optional event snapshots stay in browser memory. Wall events are stored on this computer: rows in data/monitor.db and a snapshot, thumbnail and clip per event in data/events. They are deleted after the retention period set under **Cameras** (7 days by default), or individually from **Review**. data/cameras.json holds stream addresses, including any passwords, so it stays out of git. Public demo snapshots support review by default. The export contains no images and replaces names of personal uploads with the generic label Upload.

**Reproduce the evidence**

From the project folder after installation:

~~~powershell
node --test tests/parking.test.mjs
.\.venv\Scripts\python.exe -B -m unittest discover -s tests
.\.venv\Scripts\python.exe -B tools/evaluate.py --output evidence/validation-local.json
~~~

The Python tests include a parity check: 300 random sequences go through both the browser tracker and its server copy in tracker.py, which must make identical decisions. The evaluator samples at 10 Hz and uses the same detection and tracking code as the app. By default, it uses the same .35 confidence and five-second dwell presets as the demonstration. The optional --cpu switch uses OpenCV. See [Validation](evidence/VALIDATION.md) for the results, failures and interpretation. See [Responsible AI](evidence/RESPONSIBLE_AI.md) for handling of uploads, consent, uncertainty and human oversight. The demonstration recording evidence/Demo.mp4 shows the original eight-second staged clip. The current Staged stop preset uses a six-second hold.

**Known limits**

The detector provides candidates under COCO motorcycle. It can miss small, partially covered, unusually shaped or poorly lit two-wheelers. The scene can receive a **Low visibility** result when the average grayscale level is below 26 out of 255. Some local occlusions or glare can still defeat detection in a frame that passes this check. The tracker can split a candidate across a long gap or confuse adjacent vehicles. A frozen feed that keeps sending repeated frames can mimic a stop. The zone and dwell rule can also flag a rider waiting temporarily. A human must inspect the evidence before interpreting the event as an obstruction. Results apply to the visible camera scene only.

**References**

The operator workflow follows the area timing pattern in [AXIS Object Analytics](https://help.axis.com/en-us/axis-object-analytics) and the event preview pattern in [Milestone XProtect](https://doc.milestonesys.com/xprotect/xprotect-smart-client/2025r3/en/using-the-alarm-list). The original footage and derived clips are documented in data/SOURCE.md and data/parking_fixtures.json. The OpenCV Zoo YOLOX-s license is in models/LICENSE.txt.
