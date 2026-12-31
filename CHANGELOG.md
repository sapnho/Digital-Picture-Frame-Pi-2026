# Changelog

Generated from the commit messages by `tools/gen_changelog.py`. Do not edit by hand.

## 3.48.1 (2026-12-31)

- The frame finds Syncthing again when its web page uses HTTPS ([#43](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/43))

## 3.48.0 (2026-12-31)

- Saving a picture with the QR code no longer asks for the password ([#36](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/36))

## 3.47.0 (2026-12-31)

- The Backup page explains step by step how to accept the Syncthing backup folder, and says so when it is in the wrong place ([#43](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/43))

## 3.46.3 (2026-12-31)

- Previous, Pause and Next are always on the guest page when guests may control the slideshow ([#38](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/38))

## 3.46.2 (2026-12-31)

- The guest page also opens at /add/ and /Add instead of answering "Not Found" ([#38](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/38))

## 3.46.1 (2026-12-30)

- The Backup page says to keep the Syncthing backup folder outside the picture folder ([#43](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/43))

## 3.46.0 (2026-12-29)

- Back up the settings and tags through Syncthing when the USB ports are out of reach ([#43](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/43))

## 3.45.0 (2026-12-29)

- Back up the frame to a USB stick, and bring everything back on a new SD card ([#43](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/43))

## 3.44.0 (2026-12-29)

- Captions of a portrait pair sit under their own pictures, and pairs can be spread evenly ([#42](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/42))

## 3.43.0 (2026-12-29)

- A dark box behind the caption and the clock, for bright pictures ([#41](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/41))

## 3.42.0 (2026-12-28)

- Guests can add a photo from their phone and see it on the frame right away ([#38](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/38))

## 3.41.1 (2026-12-28)

- PNGs with a transparency layer no longer break the blurred background ([#39](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/39))

## 3.41.0 (2026-12-22)

- A QR code while paused lets a phone save the picture on the frame ([#36](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/36))

## 3.40.0 (2026-12-22)

- Choose what the left and right mouse buttons do ([#35](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/35))

## 3.39.2 (2026-12-22)

- A USB stick that reports itself as ATA is mounted too ([#4](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/4))

## 3.39.1 (2026-12-22)

- After a library change the picture on screen is not shown a second time ([#34](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/34))

## 3.39.0 (2026-12-17)

- Captions in Chinese, Japanese, Korean, Thai and Indic scripts show real letters instead of empty boxes

## 3.38.0 (2026-12-17)

- Show log in Settings, under Logging, with a button to copy it for a bug report ([#28](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/28))

## 3.37.2 (2026-12-17)

- The "Saved to the config file" message goes away by itself and never shows next to "Waiting to be saved"

## 3.37.1 (2026-12-17)

- Fix import order in health.py so CI passes
- README links to the changelog ([#28](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/28))

## 3.37.0 (2026-12-17)

- The Settings page shows the Raspberry Pi's serial number, with click to copy

## 3.36.0 (2026-12-16)

- Find duplicate files in the Library and move the extra copies to the Removed list ([#31](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/31))

## 3.35.2 (2026-12-15)

- The page header shows the frame's hostname instead of Picture Frame ([#30](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/30))

## 3.35.1 (2026-12-15)

- Save button shows progress; Library folder lists refresh after uploads and mail; Upload icon and hint; one clean arrow in drop-down lists ([#30](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/30))

## 3.35.0 (2026-12-15)

- Upload from the web page with drop and folders; one scrollbar in Settings; mail skips pictures the frame already has ([#30](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/30))

## 3.34.4 (2026-12-15)

- Phones: all four tabs fit on one line, the save bar takes one row

## 3.34.3 (2026-12-15)

- Updates page: the update setting and the update note come before the release history

## 3.34.2 (2026-12-15)

- The settings preview shows the picture that is on the wall right now

## 3.34.1 (2026-12-15)

- Removed list: the picture no longer overlaps the text

## 3.34.0 (2026-12-15)

- Now playing, Library and Removed in the same soft look as the settings

## 3.33.0 (2026-12-15)

- The settings page now looks and works like the approved mockup

## 3.32.0 (2026-12-15)

- A sidebar on the settings page

## 3.31.0 (2026-12-15)

- A softer web interface, light and dark, with plain editors for schedules

## 3.30.1 (2026-12-15)

- What's new goes back to the first version
- Doctor: ask polkit when the rules folder is unreadable

## 3.30.0 (2026-12-15)

- What's new in Settings, a changelog built from the commit messages ([#28](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/28))
- Wi-Fi watchdog: restart the Pi when the router is in sight but the radio won't join
- Fix import order in cli.py (ruff)

## 3.29.1 (2026-12-13)

- A folder in the filter means that folder, not every name containing it

## 3.29.0 (2026-12-13)

- Play pictures from a USB stick, mounted automatically ([#4](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/4))

## 3.28.0 (2026-12-12)

- Two screens on one Pi 5, each with its own slideshow ([#20](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/20))

## 3.27.0 (2026-12-11)

- Videos in the same mat as photographs, as an option ([#27](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/27))

## 3.26.1 (2026-12-11)

- Wipe and push transitions move the way their names say ([#25](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/25))
- Push_right and push_down complete the push transitions ([#25](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/25))
- Portrait pairs only from the same folder, as an option ([#26](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/26))

## 3.26.0 (2026-12-11)

- Photographs by mail, the frame fetches pictures from a mailbox ([#24](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/24))

## 3.25.0 (2026-12-10)

- Picframe3 scan --move-unreadable moves damaged files out of the way ([#23](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/23))

## 3.24.1 (2026-12-10)

- Picframe3 scan says why a file could not be read ([#23](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/23))

## 3.24.0 (2026-12-09)

- Ken Burns can pan across the whole picture, like the old picframe

## 3.23.0 (2026-12-09)

- A motion sensor turns the screen on and off ([#21](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/21))
- Tags written by Windows Explorer, Lightroom and digiKam are read

## 3.22.0 (2026-12-06)

- A sharp mat shadow under a lamp, and folders above the pictures

## 3.21.0 (2026-12-04)

- An AI assistant can tag the pictures, in any language

## 3.20.0 (2026-12-04)

- AI assistants (MCP) can look at and drive the frame

## 3.19.2 (2026-11-30)

- The Now playing preview is half the size, smaller still for portrait

## 3.19.1 (2026-11-30)

- The Removed tab lists the pictures that came back, at the top

## 3.19.0 (2026-11-30)

- The Update button works without the sudo password; Syncthing rule tightened

## 3.18.1 (2026-11-30)

- The installer shows what it is doing, and asks for the password first

## 3.18.0 (2026-11-30)

- The settings page says when there is a newer version, and can install it

## 3.17.1 (2026-11-30)

- Library and Removed show whole pictures, not square cuts

## 3.17.0 (2026-11-30)

- Light on the mat comes from the top left, new setting viewer.mat_light

## 3.16.4 (2026-11-30)

- Doctor sees polkit rules in the root-only rules folder ([#7](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/7)), web page files are revalidated after an update ([#17](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/17))

## 3.16.3 (2026-11-29)

- Folders taken out of picture_folders leave the index on the next scan ([#15](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/15))

## 3.16.2 (2026-11-28)

- Muted videos decode their sound into a fakesink ([#15](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/15))

## 3.16.1 (2026-11-28)

- A stuck video moves on instead of restarting ([#15](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/15)), version shown in Settings

## 3.16.0 (2026-11-28)

- Portrait screens ([#10](https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/issues/10)), 11 issue fixes, pause toggles and resumes where it stopped

## 3.15.3 (2026-11-27)

- Fix P key: pause now toggles on keyboard and GPIO buttons

## 3.15.2 (2026-10-05)

- Video Orientation

## 3.15.1 (2026-09-17)

- Shuffle Save Fix
- Spanish issue

## 3.15.0 (2026-09-16)

- Individuelles Setup

## 3.14.0 (2026-09-16)

- Allow language selection for local date and time display

## 3.13.1 (2026-09-16)

- Installer: warn that the first steps are quiet and take a few minutes

## 3.13.0 (2026-09-15)

- Added icons
- Shuffle as default

## 3.12.0 (2026-09-14)

- Removed UI Date Fix

## 3.10.0 (2026-09-13)

- Deletion Process
- Redesign Settings Page
- Code Review
- Added SyncThing
- Missing elements added
- Added Shutdown Button
- Display on fix
- Playback Pause when display goes dark
- Image Fix
- Checks for very large files
- Network speed integrated

## 3.8.1 (2026-09-12)

- Video update
- Caption Fading

## 3.8.0 (2026-09-12)

- UI enlarged

## 3.6.0 (2026-09-12)

- Full settings in browser

## 3.4.0 (2026-09-12)

- Settings Polishing

## 3.3.0 (2026-09-12)

- Matting fixes

## 3.2.4 (2026-09-12)

- Samba Fix 2

## 3.2.3 (2026-09-12)

- Install questions fixed

## 3.2.1 (2026-09-12)

- Initial commit
