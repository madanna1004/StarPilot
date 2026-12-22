# Filament 3D view for the cluster HUD

Optional renderer for the right-hand 3D view (comma three). It uses [Google Filament](https://github.com/google/filament)
(Apache 2.0) in a separate process; `../filament_view.py` sends it each scene and draws the picture it returns.

- Build on the device, parked: `bash build.sh`. It downloads the Filament source (833 MB) the first time.
- On: `touch /data/filament/enabled`. Off: `rm /data/filament/enabled`. The HUD follows within 2 s.
- Without the file or the built helper, the HUD draws its normal raylib view.
- It also goes back to the raylib view when the helper hangs or exits, or when modelV2 `frameDropPerc` reaches 2.
  Switching off and on allows a new try.
- `/data/filament/hud.log`: starts, stops and, while driving, render and model times every 10 s.
