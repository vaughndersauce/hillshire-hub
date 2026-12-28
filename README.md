# Hillshire Hub

A small Home Assistant integration that starts an exact movie or episode from an Emby library on an Apple TV, and checks that it is really playing.

- The Emby address and API key are typed into Home Assistant's own setup page and stay there. Nothing personal is in this repository.
- One TV per setup. It is tied to one Emby device and one Emby profile, and refuses to act if either changes.
- It never replaces something that is already playing unless that is confirmed.

Set up: **Settings > Devices & services > Add integration > Hillshire Hub**, with Emby open on the TV.

It also serves one small script that shows the dashboard's own saved picture while Home Assistant is still starting. The picture stays on the device that shows it.
