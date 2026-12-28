# Hillshire Hub

A small Home Assistant integration that starts an exact movie or episode from an Emby library on an Apple TV, and checks that it is really playing.

- The Emby address and API key are typed into Home Assistant's own setup page and stay there. Nothing personal is in this repository.
- It plays in the Emby app, or in another app that is signed in to the same Emby server and accepts remote control, such as Neptune.
- One TV per setup. It is tied to one Emby device and one Emby profile, and refuses to act if either changes.
- It never replaces something that is already playing unless that is confirmed.

Set up: **Settings > Devices & services > Add integration > Hillshire Hub**, with Emby open on the TV.

It also serves one small script that shows the dashboard's own saved picture while Home Assistant is still starting. The picture stays on the device that shows it.

## Dashboard pictures from a private repository

**Add integration > Hillshire Hub > Dashboard pictures from GitHub** copies `hillshire-*.webp` files from one folder of a private repository into Home Assistant's local media folder.

- It checks every 15 minutes. The action `hillshire_hub.sync_pictures` checks right away.
- Use a fine-grained key for that one repository, with **Contents: Read-only** and nothing else. It stays in Home Assistant and is only sent to GitHub.
- Files are checked after they arrive and swapped in whole. A file is removed only if it came from the repository and was taken out of it. Other media is never touched.
- It refuses a public repository.
