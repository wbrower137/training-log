# Cardio (iPhone)

Records a Bluetooth heart rate strap for as long as you like, with the phone locked, and uploads each recording to forge. Built for the Morpheus M7, but any strap with the standard Heart Rate service works (see `experiments/hr-probe`).

- **Start** once heart rate is coming in; **Stop** asks to confirm, then asks what it was (earlier names are one tap; a new one is typed once).
- Recordings upload to forge over Tailscale (`PUT /api/hr/sessions/ID`, shape in `forge/hr.py`). One that can't upload waits on the phone and goes on the next try.
- Every recording also stays on the phone, in the Files app under On My iPhone › Cardio › Recordings.
- Zones are Peloton's five from max heart rate. The gym log's setting (More › Settings) wins when forge is reachable; zone 2 minutes join the weekly Z2 total (`docs/metrics.md`).

Swift and SwiftUI, Apple frameworks only (CoreBluetooth, Foundation); no third-party code.

## Build and install (first time)

You need a Mac with Xcode, your iPhone and a USB cable. A free Apple ID works; apps installed that way stop opening after 7 days until you press Run again. The $99/year Apple Developer Program makes an install last a year.

1. Install **Xcode** from the Mac App Store, open it once, accept the licence and add the iOS platform it offers.
2. Install **XcodeGen**, which writes the Xcode project from `project.yml`: `brew install xcodegen`.
3. Get the code and generate the project:

   ```
   git clone https://github.com/wbrower137/training-log.git ~/training-log
   cd ~/training-log/ios && xcodegen && open Cardio.xcodeproj
   ```

4. In Xcode: **Settings › Accounts › +** and sign in with your Apple ID. Then click the blue **Cardio** project at the top left, the **Cardio** target, **Signing & Capabilities**, and set **Team** to your Personal Team (or your paid team).
5. On the iPhone: plug it in and tap **Trust**. Turn on **Settings › Privacy & Security › Developer Mode** (the phone restarts).
6. In Xcode's toolbar, choose your iPhone as the destination and press **Run** (▶). The first time, the iPhone may ask you to trust the developer: **Settings › General › VPN & Device Management**.
7. In Cardio: allow Bluetooth, then **Settings** (gear): forge's address, e.g. `https://forge.your-tailnet.ts.net`, and your max heart rate.

After a `git pull`, run `xcodegen` again and press Run. Signing settings live in the generated project, so pick the Team again if Xcode asks.

**Tests:** Product › Test (⌘U) runs the packet decoder, zone and file-format tests in `CardioTests/`.

## First real test

Wear the strap, open Cardio, wait for the heart rate, press Start, lock the phone and put it in a pocket for 15 minutes or more of moving around. Then Stop, name it, and check the gym log: More › History shows the recording under its day, with zone 2 time.
