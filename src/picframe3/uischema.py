"""One description of every setting, for the settings page and the docs.

The web UI used to carry a hand-written list of the twenty settings someone had
got round to exposing.  That is the wrong shape for an appliance: the settings
that are missing are exactly the ones nobody thought about, and they drift out
of step with the code the moment a field is renamed.

So the page is generated from the dataclasses instead.  Everything in
``Config`` appears, with a sensible control chosen from its type, and this
module carries only what the type cannot say: what to call it, what it means,
which values are legal, whether it takes effect immediately, and whether it is
a secret.  ``tools/gen_config_docs.py`` reads the same two tables, so the
reference and the settings page can never disagree.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import MISSING, fields, is_dataclass
from typing import Any, get_args, get_origin

from . import screens

# --------------------------------------------------------------------------
# What each section is for
# --------------------------------------------------------------------------

SECTION_PROSE = {
    "display": "Which screen to use and how hard to drive it.",
    "slideshow": "Pacing and sequencing: how long each picture stays, how it "
                 "changes, what comes next.",
    "viewer": "How a picture is composed on screen, and what is written over it.",
    "library": "Where the photographs are and how they are indexed.",
    "sync": "Syncthing \u2014 photographs that arrive by themselves from your phone, "
            "your Mac or a NAS, without anybody copying anything.",
    "mail": "Photographs by mail \u2014 pictures that family and friends send to a "
            "mailbox end up on the frame. Only mail from the senders listed here is "
            "taken, and only its pictures and videos.",
    "upload": "Pictures from this page \u2014 drop photographs or whole folders onto "
              "the Library tab in a browser and they end up on the frame. You "
              "find them again in the Library, under the folder named below "
              "(Upload), and can filter by it there. Off until you switch it on.",
    "guest": "A page for the people standing in front of the frame: they scan a code "
             "with their phone, choose a photograph, and see it on the frame. "
             "They cannot look through your pictures or change settings there, and it "
             "asks for no password. Off until you switch it on.",
    "geo": "Turning GPS coordinates into place names for captions.",
    "mqtt": "The broker, and the Home Assistant device it announces.",
    "http": "The web interface and REST API.",
    "input": "Keyboard, touchscreen, mouse and GPIO buttons.",
    "power": "When the screen is on, off, or dimmed.",
    "motion": "A motion or presence sensor on the GPIO header: the screen comes "
              "on when somebody walks in and goes off when the room has been "
              "empty for a while. It works inside the times the sleep schedule "
              "allows and never overrules it.",
    "health": "What the frame reports about the Pi it runs on \u2014 temperature, load, memory, free space and the power supply.",
    "network": "Watching the frame\u2019s own link to the house, and mending it when it breaks.",
    "updates": "Whether the frame looks for a newer version of itself. A note beside the version on this page, nothing more.",
    "mcp": "Letting an AI assistant such as Claude look at the frame and drive it, "
           "through the Model Context Protocol at `/mcp` on this page\u2019s own address. "
           "It goes through the same door as this page: the same names it answers to, "
           "the same login if one is set, and Remove still obeys "
           "*Remove pictures from the network*. An assistant can also tag your "
           "pictures (ask it to \u201ctag the new pictures on my frame\u201d), so the "
           "tag filter finds beaches, birthdays and snow without anybody "
           "typing keywords into the files.",
    "logging": "Where log output goes.",
}

SECTION_LABELS = {
    "display": "Screen",
    "slideshow": "Slideshow",
    "viewer": "Picture and captions",
    "library": "Library",
    "sync": "Syncthing",
    "mail": "Photographs by mail",
    "upload": "Upload from the browser",
    "guest": "Photos from guests",
    "geo": "Place names",
    "mqtt": "MQTT and Home Assistant",
    "http": "Web interface",
    "input": "Buttons, keyboard and touch",
    "power": "Screen on and off",
    "motion": "Motion sensor",
    "health": "Health and temperature",
    "network": "Network watchdog",
    "updates": "Updates",
    "mcp": "AI assistants (MCP)",
    "logging": "Logging",
}

# --------------------------------------------------------------------------
# What the type cannot say
# --------------------------------------------------------------------------

NOTES = {
    "display.backend": "`auto` uses the screen if there is one, otherwise renders offscreen.",
    "display.rotate": "How the monitor hangs. `90` for a monitor turned clockwise (its top edge now on the right), `270` turned anticlockwise, `180` upside down. Picture, captions and clock are laid out upright for the turned screen; no kernel setting is needed. Takes effect on restart. If the picture comes out upside down, use the other quarter turn.",
    "display.device": "`/dev/dri/card1`. Empty takes the first card with a connected output.",
    "display.connector": "`HDMI-A-1`, `HDMI-A-2`, `DSI-1`… Empty takes the first connected output.",
    "display.second_screen": "A second monitor on the other HDMI port, with a slideshow of its own (Raspberry Pi 5, 4 GB or more). This screen is the monitor on `HDMI-A-1` (or the connector named above), the second the one on the other port. It gets its own settings page one port up, normally 9001, where its pictures, timing, framing and sleep times are set; it starts with a copy of this screen's settings. Syncthing, mail, buttons and the motion sensor stay with this screen. Takes effect on restart.",
    "display.mode": "`3840x2160@30`, `1920x1080`. Empty takes the mode the screen says it prefers, which is almost always right — name one when it is not: a 4K television asks for 2160p60, which a Pi 4 cannot drive without `hdmi_enable_4kp60` in `config.txt`. `picframe3 doctor` lists what this screen offers.",
    "display.vsync": "Page-flip on the vertical blank. Turning it off tears; it exists for debugging.",
    "display.fps_limit": "Only applies while something is animating; a still picture draws no frames.",
    "display.background": "Red, green, blue, alpha, each 0–1. Shown around a picture that does not fill the screen.",
    "display.brightness": "0–1, applied in the shader and to the backlight if there is one.",
    "slideshow.interval": "Seconds each picture stays on screen.",
    "slideshow.transition": "Any name from `picframe3 transitions`, or `random`.",
    "slideshow.transition_time": "Seconds the change from one picture to the next takes.",
    "slideshow.transition_choices": "Which transitions `transition: random` may draw from. None ticked means the standard pool.",
    "slideshow.order": "`shuffle` gives every picture exactly one turn per round, in a fresh random order each round, and keeps the round in the index — so reboots, rescans and newly copied photographs cannot rob the pictures still waiting. `random` has no memory and may repeat. The order last picked on the web page or in Home Assistant is kept through a restart, even if it was never saved; this value is where a new frame starts, and editing it by hand overrides the remembered choice.",
    "slideshow.recent_days": "Pictures newer than this are shown first in each shuffle round.",
    "slideshow.reshuffle_after": "Complete passes over the library before the order is shuffled again.",
    "slideshow.portrait_pairs": "Two upright photographs side by side on a landscape screen, each with its own caption.",
    "slideshow.portrait_pairs_same_folder": "With portrait pairs on, an upright photograph is paired only with another one from its own folder, taken from further along the round if need be. When its folder has none left, it is shown on its own. Useful when the folders hold one trip or one year each.",
    "slideshow.shuffle": "Kept only so a migrated picframe configuration still loads. It is ignored: `order` alone decides.",
    "slideshow.paused": "Whether the frame starts paused.",
    "slideshow.video_loop": "Repeat a short video until the picture interval is up, instead of moving on when it ends.",
    "slideshow.video_mute": "Videos are silent by default; a frame on a shelf that suddenly talks is startling.",
    "slideshow.video_max_seconds": "Cut every video off after this many seconds. 0 plays each one to the end, however long it is \u2014 a video is never cut short by the picture interval.",
    "slideshow.kenburns": "Slow pan and zoom across each picture.",
    "slideshow.kenburns_style": "**Slow zoom** (`zoom`) moves gently into each picture as it is laid out, mat and all, and ends near the middle. **Pan across the whole picture** (`pan`) is the old picframe's Ken Burns: the whole photograph fills the screen and the view travels from one edge of it to the other, so the top and bottom of an upright photo or the ends of a panorama come into view in turn. While it is on, pictures are not put in a mat or on a blurred copy, because the photograph itself is what moves.",
    "slideshow.kenburns_zoom": "How far in the zoom goes, e.g. 1.12 = 12% larger than the screen. With *Pan across the whole picture* it is how much extra room there is to move, so a picture shaped like the screen still drifts.",
    "viewer.fit": "How a picture is placed on the screen. `auto` decides by shape and is what most frames want.",
    "viewer.fit_choices": "What `fit: auto` may do with a picture whose shape does not match the panel. Several means \"pick one of these\", chosen from the file path so a given photograph always looks the same. A picture that already matches the panel is shown edge to edge regardless, because that crops nothing.",
    "viewer.fit_close": "What `fit: auto` does with a picture close to the screen's shape (within `mat_tolerance`): `cover` fills the screen and crops the small difference, `blur` shows all of it on a blurred copy of itself, `contain` on the background colour.",
    "viewer.blur_amount": "Radius of the blurred backdrop behind a letterboxed picture.",
    "viewer.blur_zoom": "How far the blurred backdrop is enlarged, so its edges are off screen.",
    "viewer.blur_dim": "0 = black edges, 1 = the blurred copy at full strength.",
    "viewer.upscale_limit": "Beyond this the frame blur-fills rather than enlarging a small picture.",
    "viewer.shrink_oversized": "What happens to a picture past that size. On, the frame opens it once in a separate process and keeps a screen-sized copy in its cache, so the photograph is shown from then on; the original is never moved, changed or deleted. Off leaves such a picture out of the slideshow.",
    "viewer.max_decode_megapixels": "The largest picture the frame will open. A photograph from a camera or a phone is scaled down while it is decoded and never reaches this; a huge PNG or TIFF scan cannot be, and would take the frame down with it, so past this size it is skipped and the log says so. 0 turns the limit off.",
    "viewer.mat_style": "Tick several and each picture gets one of them. `polaroid` deliberately sits the print high with a deep lower margin; if pictures look badly centred, this style is usually why.",
    "viewer.mat_tolerance": "How different the picture and screen shapes must be before `auto` mats: the share of the screen an uncropped picture would leave empty, `1 - smaller ratio / larger ratio` of the two width-to-height ratios. A 3:2 photo on a 16:9 screen leaves `1 - 1.5/1.778 = 0.156`, a portrait 2:3 photo `0.625`; so `0.2` mats portraits and not 3:2 landscapes. `-1` always mats.",
    "viewer.mat_outer_color": "Red, green, blue, 0–255. Empty derives the colour from the photograph.",
    "viewer.mat_inner_color": "Red, green, blue, 0–255. Empty is a darker shade of the outer mat.",
    "viewer.mat_outer_border": "Width of the board, in pixels at 1080p, scaled to your panel.",
    "viewer.mat_inner_border": "Width of the inner mat, for the double styles.",
    "viewer.mat_texture": "Paper grain on the outer board — picframe's own board scan.",
    "viewer.mat_inner_texture": "Usually off: smooth card against the textured board.",
    "viewer.mat_auto_inner_color": "Off makes the inner mat a darker shade of the outer instead of its own colour from the photograph.",
    "viewer.mat_bevel_width": "The chamfered cut of the opening, in pixels at 1080p, for the `*_bevel` styles.",
    "viewer.mat_spread_pairs": "For two portraits side by side in a mat: the board is equally wide left of, between and right of the pictures. Off, the two stand close together in the middle. The pictures are the same size either way.",
    "viewer.mat_videos": "Videos go in the same mat as photographs: when a photograph of the video's shape would be matted (always with fit `mat`, or by the rules of `auto`), the video plays inside the mat's window instead of over the whole screen. Off, videos play over the whole screen as before.",
    "viewer.mat_light": "**A lamp from the top left** is a framed print under a ceiling light: the mat casts a thin, nearly black shadow along the top and left edges of the photograph, and the bottom and right edges of the opening catch a little light. **Soft light from the top left** is the same direction with a wide, soft shadow, as by a window. **Even all round** puts the same soft shadow on all four edges of the photograph, the look before 3.17.0. In all three the cut edges of a chamfered opening are dark at the top left and bright at the bottom right. The float styles sit on the board and have no shadow inside the opening either way.",
    "viewer.font": "Path to a .ttf. Empty finds DejaVu, Noto or Liberation. Characters it has no glyph for (Chinese, Japanese, Korean, Thai, Indic…) are drawn with a Noto fallback font when fonts-noto-core and fonts-noto-cjk are installed. Han characters with no kana or Hangul beside them take the letter shapes of the frame's locale: zh_TW Traditional, zh_CN Simplified, ko_KR Korean, anything else Japanese.",
    "viewer.show_text": "What is written over the picture, in the order it is written.",
    "viewer.text_separator": "Written between the caption elements.",
    "viewer.text_size": "Caption type size, in pixels at 1080p.",
    "viewer.text_seconds": "How long the caption stays up after each change. 0 writes nothing by itself — the caption then appears only when you ask for it.",
    "viewer.peek_seconds": "How long the caption stays up when you *ask* for it — the Home Assistant button, the `i` key — rather than the seconds it gets by itself. A deliberate look wants longer than a glance.",
    "viewer.text_justify": "Left, centred or right. A pair of portraits always centres each caption under its own picture.",
    "viewer.text_opacity": "0–1.",
    "viewer.text_margin_x": "Gap from the side of the screen to the caption.",
    "viewer.text_margin_y": "Gap above and below the caption inside its band.",
    "viewer.text_background": "What keeps the caption legible over a bright picture. **The lower edge of the picture gets darker** is the quieter one, but it is darkest at the very edge of the screen and weaker where the words are. **A dark box behind the words** covers less of the picture and is easier to read.",
    "viewer.text_scrim": "How dark that is, 0–1. The box behind the clock uses it too. 0 leaves out both.",
    "viewer.date_format": "strftime: `%-d %B %Y` is \"7 September 2026\", `%d.%m.%Y` is \"07.09.2026\".",
    "viewer.locale": "Which language month and day names come out in: `de_DE.UTF-8`, `fr_FR.UTF-8`. Empty uses the system's own, which under systemd is usually English whatever the Pi is set to. A language has to be built on the Pi before it works, and only the one chosen here is built: the installer does it, or `picframe3 setup --yes` after choosing a new one here. `doctor` says whether it is. Only the dates change — the system, the installer and this page stay in English.",
    "viewer.show_clock": "A large clock over the picture.",
    "viewer.clock_format": "strftime: `%H:%M` or `%-I:%M %p`.",
    "viewer.clock_size": "Type size, in pixels at 1080p.",
    "viewer.clock_position": "Top or bottom, left, centre or right.",
    "viewer.clock_opacity": "0–1.",
    "viewer.clock_background": "A dark box behind the time, for bright pictures. It is as dark as the one behind the caption (`viewer.text_scrim`).",
    "viewer.clock_offset_pct": "How far in from the corner, as a percentage of the screen: across, then down.",
    "viewer.clock_extra_file": "If this file exists its contents are written under the time, much smaller — a weather line, a countdown, anything that writes to it.",
    "viewer.overlay_image": "If this PNG exists it is drawn over the picture, under the caption. A hook for anything.",
    "viewer.pause_qr": "While the slideshow is paused, a QR code appears at the bottom right. A phone on the same network that scans it opens a page with the picture on it, to save the original file. The original carries everything the camera wrote into it, including where it was taken. The code also gives away the frame's address, and without a password under Web interface whoever scans it can open these settings too. The phone is never asked for a password here, even if there is one: the link opens only what is on the frame at that moment, and it stops working an hour later.",
    "viewer.no_files_img": "Shown when there is nothing to show. Empty is the picture that ships with the frame; a path is your own; `none` draws a plain screen naming the folders it looked in.",
    "library.picture_folders": "`~` is your home directory.",
    "library.usb_stick": "Plug in a USB stick (exFAT or FAT32) and the frame shows only the pictures on it, within a few seconds of the stick being read. Pull it out and the slideshow goes back to the folders above. The stick appears as `/media/usb`; a stick with no pictures on it changes nothing. If you added a line for `/media/usb` to /etc/fstab by hand, take it out: the frame now mounts the stick itself.",
    "library.database": "The index. Moving it starts an empty library.",
    "library.follow_links": "Follow symbolic links while scanning.",
    "library.include_videos": "Index video files as well as photographs.",
    "library.ignore_hidden": "Skip dot-files and dot-folders.",
    "library.exclude": "Folder names to skip anywhere in the tree.",
    "library.watch": "inotify: new photographs appear within seconds.",
    "library.rescan_interval": "Full walk as a backstop behind inotify, in seconds. 0 disables it.",
    "library.scan_on_start": "Index at startup. Off is faster to start but new files wait for the watch.",
    "library.deleted_folder": "Where “Remove” moves a picture. Every removal is written to removals.jsonl in this folder — when it went, where it came from, and what it was. A removed picture also stays out of the slideshow if the file turns up again, under any name, from a sync or a backup; the Removed tab says when that has happened and is where you let it back in. That tab reads the journal, can put a picture back, and can empty the trash: that deletes the files and keeps the lines about them.",
    "library.subfolder": "Show only the pictures in this folder and the folders inside it. Pick one of your folders, or type part of a name to catch every folder that contains it. Empty shows everything.",
    "library.prune_max_fraction": "How much of the index one scan may drop, as a fraction. A picture folder on a stick or a share is briefly absent now and then, and every file under it then looks deleted — this is what stops that from throwing away the play history and the place names. 0 removes the safeguard.",
    "sync.enabled": "Run Syncthing on this frame. Switching it on installs it if it is missing and starts it with the Pi; switching it off stops it and leaves the folder, the pairings and the photographs exactly where they are.",
    "sync.folder_path": "The folder Syncthing keeps in step. Empty means your first picture folder, which is almost always the right answer.",
    "sync.folder_label": "What this folder is called on your phone and your Mac.",
    "sync.folder_id": "The id the two sides agree on. Changing it afterwards means pairing the folder again, so leave it alone unless you have a reason.",
    "sync.folder_type": "**Send & receive** is two-way: photographs arrive, and what the frame does to them travels back \u2014 including a removal. **Receive only** takes photographs and never sends a change of its own, so Remove on the frame stays on the frame. **Send only** is the frame handing pictures out and taking none.",
    "sync.versioning_days": "Days Syncthing keeps its own copy of anything deleted or overwritten in that folder \u2014 the safety net under a two-way folder. 0 switches the trash can off.",
    "sync.gui_lan": "Syncthing listens on the frame itself out of the box, which on a Pi with no browser means nobody can open its page. On makes it reachable from your own network, the way the frame\u2019s own page is \u2014 and, like it, with no password in front of it.",
    "sync.gui_port": "The port Syncthing\u2019s own page is served on. 8384 unless something else on the frame already wants it.",
    "mail.enabled": "Look into the mailbox every few minutes and put the pictures and videos from known senders on the frame. Best with a mailbox of its own, made for the frame, whose address only the family knows.",
    "mail.host": "The mail server\u2019s IMAP address: `imap.gmail.com`, `outlook.office365.com`, `imap.mail.me.com` (iCloud), `imap.gmx.net`, `imap.web.de`.",
    "mail.port": "993 with SSL, 143 with STARTTLS.",
    "mail.security": "How the connection is encrypted. **SSL** on port 993 is what almost every provider offers. There is no unencrypted choice, because the password would cross the network as plain text.",
    "mail.username": "Usually the whole email address.",
    "mail.password": "Gmail, Outlook and iCloud need an app password here, made in the account\u2019s security settings, not the normal one. Stored in the config file in plain text, so keep that file to yourself.",
    "mail.mailbox": "The folder in the mailbox to look in. `INBOX` unless a filter at the provider sorts the pictures somewhere else.",
    "mail.senders": "Who may send pictures: `anna@example.com` for one address, `@example.com` for everybody at that domain, `*` for anybody. Empty takes nothing. A sender address is easy to forge, so mail that the provider itself marked as forged (DMARC) is left alone too, and the frame\u2019s own address is best kept within the family.",
    "mail.check_minutes": "How often the frame looks. Mail from a whole backlog is fetched in steps of 25, a little after one another.",
    "mail.save_to": "The folder for the pictures, inside your first picture folder. Each file is named after the day the mail was sent, followed by its own name. In the Library, pick this folder in the folder list to see just these pictures. Empty puts them straight into the picture folder.",
    "upload.enabled": "Let a browser put pictures and videos on the frame from the web page. Whoever can open this page can then add pictures, so with no password on the web interface (`http.auth_user`) that is anybody on your network. Pictures that are on the frame already are not saved a second time.",
    "upload.save_to": "The folder for the uploaded pictures, inside your first picture folder. A folder that is dropped on the page keeps its name as a subfolder here, up to four levels deep, and a name that is taken gets a number. Empty puts them straight into the picture folder.",
    "upload.max_file_mb": "The largest single file the frame takes, in megabytes. A video from a phone is often a few hundred. The frame also refuses a file when the disk would be left with less than a quarter of a gigabyte.",
    "mail.after_fetch": "**Keep** leaves every mail in the mailbox and remembers which ones it has already looked at. **Delete** deletes a mail once all its pictures are on the frame, which keeps a small mailbox from filling up. Mail from anybody else is never touched.",
    "geo.enabled": "Reverse-geocode GPS coordinates into place names.",
    "geo.contact": "**Required when enabled.** Nominatim's usage policy needs a way to reach you.",
    "geo.language": "Two-letter code: the language place names come back in.",
    "geo.cache": "Nominatim's replies, kept forever. Re-wording place names never costs a request.",
    "geo.detail": "How much of an address a caption shows. Changing it rewrites the names already in the index, from the cache.",
    "geo.suppress": "Place names never to show — your own country, say.",
    "geo.key_order": "Used when **How much of the address** is set to Custom. **One tier per line**, and within a line the keys you would accept for that tier, best first — the first one this particular address actually has is the one written, and the rest of the line is skipped. That is what makes a single setting behave the same in France and in Germany: a French hamlet comes back as `village`, a German one as `isolated_dwelling`, and a line reading `village, isolated_dwelling, town` catches both.",
    "mqtt.enabled": "Announce the frame to Home Assistant and accept commands.",
    "mqtt.host": "Your broker. Home Assistant's built-in Mosquitto is usually the Home Assistant host itself.",
    "mqtt.port": "1883 plain, 8883 with TLS.",
    "mqtt.username": "Leave empty for an open broker.",
    "mqtt.password": "Stored in the config file in plain text, so keep that file to yourself.",
    "mqtt.tls_ca": "Path to a CA certificate; use port 8883 with it.",
    "mqtt.tls_insecure": "Skip certificate verification. For a self-signed broker on your own LAN.",
    "mqtt.device_id": "Identifies this frame. Change it if you have two.",
    "mqtt.device_name": "What Home Assistant calls the device.",
    "mqtt.discovery_prefix": "`homeassistant` unless you changed it there.",
    "mqtt.topic_prefix": "The frame publishes under `<prefix>/<device_id>/…`.",
    "mqtt.publish_interval": "Heartbeat, in seconds. State is also published the moment anything changes.",
    "mqtt.publish_image": "Send the picture itself to Home Assistant, so a dashboard can show what is on the frame. The photograph, not the screen \u2014 it is there even while the display is off.",
    "mqtt.image_width": "Longest edge of that picture, in pixels. 1280 looks right on a dashboard and on a phone; larger costs more on every change.",
    "mqtt.image_quality": "JPEG quality for it, 1\u2013100.",
    "http.enabled": "This web interface and the REST API.",
    "http.host": "`0.0.0.0` listens on every network; `127.0.0.1` only on the frame itself.",
    "http.port": "The port this page is served on.",
    "guest.enabled": "Let guests add photographs at `http://<this frame>:9000/add`. That page never asks for a password, so anybody on your network can add pictures there and put them on the screen straight away. The pictures go into the folder chosen under Upload, with the same size limit; uploads from this page itself do not have to be on.",
    "guest.allow_controls": "Show Previous, Pause and Next on the page for guests, so that they can stop on their photograph. A guest\u2019s pause ends by itself after ten minutes.",
    "http.auth_user": "Set this and the password to require a login.",
    "http.auth_password": "Only used when a user name is set.",
    "http.allow_delete": "Let the Remove button — and Home Assistant's *Remove current picture* — move pictures out of the library. Off refuses both, and a picture can then only be removed at the frame itself, with a button or a key. Nothing is ever unlinked either way: “remove” means moved to the deleted folder, and the Removed tab can put it back.",
    "http.allowed_hosts": "Extra names this frame answers to. It already answers to `localhost`, to its own hostname and to any address on your own network; add a name here only if you reach it through a reverse proxy or an unusual local domain. A request arriving under some other name is refused, which is what stops a web page from using your browser as a way in.",
    "mcp.enabled": "Answer at `http://<this frame>:9000/mcp`. An assistant connected there can see what is on the screen, search the library, skip, pause, filter, switch the screen and change settings \u2014 everything on this page except the web interface's own settings, this section and the passwords. Off by default; takes effect at once, no restart.",
    "mcp.allow_destructive": "Also offer removing the picture on screen, restarting, shutting the Pi down and installing an update. Off leaves those to this page and Home Assistant. Emptying the trash or deleting a removed picture for good is never offered to an assistant.",
    "mcp.tag_languages": "When an assistant tags your pictures, it names every tag in each of these languages: `de, en, fr`. Empty means the caption language and English. A filter or search finds a tag by any of its names, so *Strand*, *beach* and *plage* select the same pictures. Tags already saved keep their names; new ones get the new languages.",
    "mcp.use_ai_tags": "Let the tag filter and the library search find the tags an assistant gave your pictures, as well as the tags written in the photo files. AI tags live only in the frame's index, never in the files. Off leaves them unused until it is switched on again.",
    "http.cors_origins": "Named sites that may call this API from a browser, e.g. `https://ha.example.com`. Anything listed here can do everything this page can do — skip pictures, change settings, remove photographs — on behalf of anyone who visits it while on your network. Leave it empty unless you are embedding the API somewhere. `*` is refused: it would grant that to every site on the web.",
    "input.keyboard": "A keyboard plugged into the Pi, read straight from evdev.",
    "input.touch": "A touchscreen: swipe left for the next picture, right for the previous one. "
                   "A tap shows the caption, a tap near the top pauses or resumes, and a "
                   "swipe down turns the screen off.",
    "input.mouse": "A mouse plugged into the Pi. There is no pointer on the screen: each button "
                   "does one thing, wherever the mouse is. Off by default; a stray mouse should "
                   "not skip pictures.",
    "input.mouse_left": "What a click with the left button does, while the mouse is switched on.",
    "input.mouse_right": "What a click with the right button does, while the mouse is switched on.",
    "input.gpio_buttons": "BCM pin numbers, e.g. `{\"next\": 17, \"pause\": 27}`.",
    "input.gpio_pull_up": "Buttons wired to ground, which is the usual way.",
    "input.wake_on_input": "Any button press turns the screen back on.",
    "input.keymap": "evdev key names per action, e.g. `KEY_RIGHT`. A key bound to "
                    "`pause` toggles: one press pauses, the next carries on.",
    "power.enabled": "Named `enabled`, not `on`: YAML reads a bare `on:` key as a boolean.",
    "power.schedule": "`{\"all\": [\"22:30-07:00\"]}` — ranges may cross midnight, and weekday names work in place of `all`.",
    "power.dim_schedule": "`{\"19:00-22:30\": 0.45}` — brightness, not on/off.",
    "motion.enabled": "Read the sensor and let it switch the screen. Takes effect at once, and the Motion card on this page shows what the sensor sees, so you can wave at it and watch.",
    "motion.pin": "BCM number of the pin the sensor\u2019s OUT is wired to. GPIO 4 is header pin 7; power the sensor from pin 2 (5 V) and ground on pin 6. Not a pin that is already a button.",
    "motion.active_high": "On for a PIR such as the HC-SR501 and for the OUT pin of an mmWave module such as the LD2410: both are high while they see somebody. A PIR notices movement, so somebody standing still in front of the frame can look like an empty room; an mmWave module notices presence and does not have that problem.",
    "motion.idle_minutes": "Nobody seen for this long and the screen goes off. 0 means the sensor only ever turns the screen on. Once woken, the screen stays on at least two minutes, whatever this says.",
    "motion.manual_minutes": "After somebody switches the screen on or off by hand \u2014 this page, Home Assistant, a key or a button \u2014 the sensor leaves it alone this long, so \u201coff, we are watching a film\u201d holds. The next start or end of a sleep period clears it.",
    "network.enabled": "Check every so often that the frame can still reach the house, and say so in Home Assistant. Switch it off if the frame has no router by design, such as a hotspot or a direct cable to one computer.",
    "network.target": "Empty means your router, found automatically. Never put an address on the internet here — the frame would mend a link that is not broken.",
    "network.interface": "Empty means whichever interface the frame actually uses.",
    "network.failures": "Three checks a minute apart is several minutes of real silence, not one lost packet.",
    "network.repair": "Off watches and reports but never touches the connection.",
    "network.interval": "Seconds between checks. A minute is plenty \u2014 the frame is looking for an outage, not measuring latency.",
    "network.attempts": "Ping runs per check. One lost packet is not an outage; needing all of them to fail is what makes a failed check mean something.",
    "network.timeout": "How long to wait for a reply before that run counts as lost.",
    "network.settle": "After mending, wait this long before checking again \u2014 a link that has just come back needs a moment to finish coming back.",
    "network.cooldown": "The safety catch: however bad it looks, never mend more than once in this window.",
    "network.reboot_if_seen_minutes": "Last resort, and the one that matters: when the frame can still see its own Wi-Fi but has not been able to join it for this many minutes, restart the Pi. The router is up, so the fault is in the frame \u2014 typically a Wi-Fi driver left hanging after the router changed channel to avoid radar. Reconnecting cannot fix that; only a restart does. A router that is switched off, at night or in a power cut, is never answered with a restart, because the frame cannot see its network then. 0 turns this off.",
    "network.reboot_after_hours": "The backstop: restart the Pi once the network has been gone this many hours, whatever the cause, for a radio too broken even to look for networks. Twelve outlasts a Wi-Fi switched off every night. It counts from the start of the outage. 0 turns it off. Neither restart happens until the network has been up once since the frame started, nor in the first hour after a boot.",
    "health.enabled": "Measure the Pi’s temperature, load, memory and free space, and report them to Home Assistant and this page.",
    "health.interval": "Seconds between readings. Taken on a background thread, so it never interrupts a transition.",
    "health.disk_path": "Which disk the free-space reading is about. Empty means your first picture folder — the one that actually fills up.",
    "updates.check": "Once a day, compare this version with the one on GitHub and, when there is a newer one, say so at the foot of this page. No notification, nothing on the screen or in Home Assistant. Off means the frame never contacts GitHub.",
    "logging.level": "DEBUG · INFO · WARNING · ERROR",
    "logging.file": "Empty logs to the journal only.",
    "logging.journald": "Log through systemd, so `journalctl -u picframe3@pi` works.",
}

#: Labels where turning the field name into words is not good enough.
# What the settings page says where the config file's own wording would be
# jargon.  NOTES above is what docs/CONFIG.md prints, for someone reading the
# file; these are the same settings explained for someone using the page, with
# no braces, key names or YAML in them.
UI_NOTES = {
    "power.enabled": "Switch the sleep schedule on or off. Off keeps the screen on all day.",
    "power.schedule": "When the screen turns itself off. A time may run past midnight, "
                      "for example from 22:30 until 07:00.",
    "power.dim_schedule": "When the screen gets dimmer instead of going off, and how "
                          "bright it stays.",
    "input.gpio_buttons": "Which pin on the Raspberry Pi each push button is wired to.",
    "input.keymap": "Which key on a connected keyboard does what. A key set to "
                    "\u201cPause or resume\u201d works as a switch: one press pauses, "
                    "the next carries on.",
}

LABELS = {
    "power.enabled": "Use a sleep schedule",
    "power.schedule": "Screen off",
    "power.dim_schedule": "Dimming",
    "input.gpio_buttons": "Push buttons",
    "input.keymap": "Keyboard keys",
    "input.mouse_left": "Left mouse button",
    "input.mouse_right": "Right mouse button",
    "fps_limit": "Frame rate limit",
    "kenburns": "Ken Burns pan and zoom",
    "kenburns_style": "Ken Burns movement",
    "kenburns_zoom": "Ken Burns zoom",
    "video_max_seconds": "Stop a video after (s)",
    "transition_time": "Transition length (s)",
    "interval": "Seconds per picture",
    "recent_days": "Treat photographs as new for (days)",
    "mat_spread_pairs": "Spread portrait pairs evenly",
    "mat_videos": "Put videos in a mat too",
    "usb_stick": "Play pictures from a USB stick",
    "portrait_pairs_same_folder": "Pair portraits only from the same folder",
    "reshuffle_after": "Reshuffle after (rounds)",
    "text_seconds": "Caption stays up for (s)",
    "peek_seconds": "When asked for, stays up for (s)",
    "viewer.locale": "Language for dates",
    "viewer.pause_qr": "QR code to save the picture while paused",
    "max_decode_megapixels": "Largest picture to open (MP)",
    "shrink_oversized": "Shrink a too-large picture instead of skipping it",
    "display.mode": "Screen mode",
    "display.second_screen": "Second screen with its own slideshow",
    "transition_choices": "Transitions “random” may use",
    "fit_choices": "What “auto” may do with a mismatched picture",
    "fit_close": "What “auto” does with a nearly matching picture",
    "mat_style": "Mat styles",
    "mat_light": "Light on the mat",
    "show_text": "Caption elements",
    "text_background": "Behind the caption",
    "text_scrim": "Darkness behind the text",
    "clock_background": "Behind the clock",
    "text_separator": "Between caption elements",
    "clock_offset_pct": "Clock offset from the corner (%)",
    "clock_extra_file": "Second clock line, read from",
    "key_order": "Custom address tiers",
    "tls_ca": "TLS certificate authority",
    "tls_insecure": "Skip TLS verification",
    "mqtt.device_id": "Device ID",
    "http.auth_user": "User name",
    "http.auth_password": "Password",
    "http.allow_delete": "Remove pictures from the network",
    "http.cors_origins": "Sites allowed to call this API",
    "http.allowed_hosts": "Extra names the frame answers to",
    "mcp.enabled": "Let an assistant connect",
    "mcp.allow_destructive": "Also allow remove, restart, shut down and update",
    "mcp.tag_languages": "Languages for AI tags",
    "mcp.use_ai_tags": "Filter and search by AI tags",
    "library.prune_max_fraction": "Most of the index one scan may drop",
    "gpio_pull_up": "GPIO pull-up",
    "gpio_buttons": "GPIO buttons",
    "journald": "Log to the journal",
    "subfolder": "Show only this subfolder",
    "sync.enabled": "Run Syncthing on the frame",
    "sync.folder_path": "Folder kept in step",
    "sync.folder_label": "Name on your other machines",
    "sync.folder_id": "Folder id",
    "sync.folder_type": "Which way photographs travel",
    "sync.versioning_days": "Keep deleted files for (days)",
    "sync.gui_lan": "Syncthing\u2019s own page on the network",
    "sync.gui_port": "Syncthing\u2019s port",
    "mail.enabled": "Fetch pictures from a mailbox",
    "mail.host": "Mail server (IMAP)",
    "mail.port": "Port",
    "mail.security": "Encryption",
    "mail.username": "User name",
    "mail.password": "Password",
    "mail.mailbox": "Folder in the mailbox",
    "mail.senders": "Who may send pictures",
    "mail.check_minutes": "Look every (minutes)",
    "mail.save_to": "Save the pictures in",
    "mail.after_fetch": "Afterwards",
    "upload.enabled": "Allow uploads from the web page",
    "upload.save_to": "Save the pictures in",
    "upload.max_file_mb": "Largest file (MB)",
    "guest.enabled": "Let guests add photos",
    "guest.allow_controls": "Guests may control the slideshow",
    "detail": "How much of the address",
    "suppress": "Never show these names",
    "dim_schedule": "Dimming schedule",
    "motion.enabled": "Use a motion sensor",
    "motion.pin": "GPIO pin (BCM)",
    "motion.active_high": "Sensor output is high when it sees somebody",
    "motion.idle_minutes": "Screen off after this many quiet minutes",
    "motion.manual_minutes": "A switch by hand holds for (minutes)",
    "network.enabled": "Watch the connection",
    "network.target": "Ping this address",
    "network.interface": "Interface to reconnect",
    "network.interval": "Seconds between checks",
    "network.attempts": "Ping runs per check",
    "network.timeout": "Seconds to wait for a reply",
    "network.failures": "Failed checks before repairing",
    "network.repair": "Repair the connection",
    "network.cooldown": "Seconds between repairs",
    "network.settle": "Seconds to settle after a repair",
    "network.reboot_after_hours": "Restart the Pi after this many hours offline",
    "network.reboot_if_seen_minutes": "Restart the Pi when it sees its Wi-Fi but cannot join, minutes",
    "health.interval": "Seconds between readings",
    "health.disk_path": "Free space reported for",
    "health.enabled": "Report the Pi\u2019s health",
    "updates.check": "Look for a newer version",
    "mqtt.publish_image": "Send the current picture",
    "mqtt.image_width": "Picture width sent (px)",
    "mqtt.image_quality": "Picture quality sent",
}

# --------------------------------------------------------------------------
# Settings that name a file, and where a file is allowed to be
# --------------------------------------------------------------------------
# The web interface is deliberately open on the LAN, and several settings take
# a free path.  Without a check, anyone who can reach the frame can point
# ``logging.file`` at ``~/.bashrc`` or ``~/.config/systemd/user/*.service`` and
# have the frame itself write to it -- turning "can change a setting" into "can
# run code at the next login".  So the paths are confined to the places a
# picture frame legitimately keeps things.

#: Settings whose value is a filesystem path (or a list of them).
PATH_KEYS = {
    "logging.file",
    "library.database",
    "library.deleted_folder",
    "library.picture_folders",
    "sync.folder_path",
    "viewer.overlay_image",
    "viewer.font",
    "viewer.clock_extra_file",
    "viewer.no_files_img",
    "geo.cache",
    "mqtt.tls_ca",
    "health.disk_path",
}

#: Where those paths may point.  The home directory covers the photographs, the
#: index and the logs as the frame ships them; the mount points cover a USB
#: stick or a NAS; ``/var/lib/picframe3`` is the system-wide install's own
#: state; ``/tmp`` is scratch.  ``/dev/shm`` is here because two settings (the
#: overlay image and the second clock line) default into it -- it is a tmpfs
#: that evaporates on reboot, so nothing durable can be planted there.  The two
#: font directories are read-only to the frame's own user and are where a
#: system font actually lives, which ``viewer.font`` has always been able to
#: name.
ALLOWED_PATH_ROOTS = ("/media", "/mnt", "/srv", "/var/lib/picframe3",
                      "/tmp", "/dev/shm",
                      "/usr/share/fonts", "/usr/local/share/fonts")

#: The frame's own dot-directories under the home directory.  Hidden paths are
#: otherwise refused (see below) and these three are where the index, the
#: geocache and the config actually live, so they are named rather than
#: excepted by a rule.
STATE_DIRS = (".local/share/picframe3", ".config/picframe3", ".cache/picframe3")


def allowed_path_roots() -> tuple[str, ...]:
    """The roots, with the current user's home resolved in."""
    home = os.path.realpath(os.path.expanduser("~"))
    return (home, *(os.path.join(home, d) for d in STATE_DIRS), *ALLOWED_PATH_ROOTS)


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + os.sep)


def path_is_allowed(value: str, extra_roots: Sequence[str] = ()) -> bool:
    """Whether a single path may be written into a setting.

    ``realpath`` first, so neither ``..`` nor a symlink the caller planted
    earlier can walk out of an allowed root.  An empty value is allowed: that
    is how these settings are switched off.

    Being inside the home directory is not on its own enough, because the
    interesting targets are all *in* it: ``~/.bashrc``, ``~/.profile``,
    ``~/.config/systemd/user/anything.service``.  Every one of them is hidden,
    and nothing a picture frame legitimately reads or writes is -- except its
    own three state directories, which are listed above.  So a hidden
    component anywhere below a general root is refused.
    """
    text = str(value or "").strip()
    if not text:
        return True
    resolved = os.path.realpath(os.path.expanduser(text))
    home = os.path.realpath(os.path.expanduser("~"))
    for state in STATE_DIRS:
        if _within(resolved, os.path.join(home, state)):
            return True
    # Wherever the frame's own pictures already live counts as one of its
    # places.  A library at /photos or /data/bilder loads from the config file
    # perfectly well, and without this the owner could not re-save that same
    # value from the settings page: the page would refuse a path the frame is
    # already using, which reads as the page being broken.
    for root in extra_roots:
        if root and _within(resolved, os.path.realpath(os.path.expanduser(root))):
            return True
    for root in (home, *ALLOWED_PATH_ROOTS):
        if not _within(resolved, root):
            continue
        below = os.path.relpath(resolved, root)
        return not any(part.startswith(".") and part not in (".", "..")
                       for part in below.split(os.sep))
    return False


def config_roots(config: Any) -> tuple[str, ...]:
    """The places a particular configuration already points at.

    Passed to :func:`check_path_setting` so that a frame whose pictures live
    somewhere unusual can still have its own settings written back.
    """
    if config is None:
        return ()
    out: list[str] = []
    try:
        out.extend(config.library.picture_folders)
        out.append(os.path.dirname(os.path.expanduser(config.library.database)))
        out.append(config.library.deleted_folder)
    except AttributeError:                     # pragma: no cover - defensive
        return ()
    return tuple(p for p in out if p)


def check_path_setting(key: str, value: Any, config: Any = None) -> str | None:
    """``None`` when the setting may be written, else why it may not.

    One helper for every surface -- the HTTP API, and MQTT through the app --
    so a path the web interface refuses cannot be smuggled in over the broker.
    """
    if key not in PATH_KEYS:
        return None
    extra = config_roots(config)
    values = value if isinstance(value, (list, tuple)) else [value]
    for item in values:
        if isinstance(item, (dict, list, tuple)):
            return f"{key} takes a path, not {type(item).__name__}"
        if not path_is_allowed(item, extra):
            roots = ", ".join((*allowed_path_roots(), *extra))
            return (f"{key} may not point at {item!r}: the frame only reads "
                    f"and writes visible files under {roots}")
    return None


#: Free-text fields whose value is a secret and must never be echoed back.
#: The web interface is usually open on a home network, so ``GET /api/config``
#: returning the MQTT password in clear would be a real leak.
SECRETS = {"mqtt.password", "http.auth_password", "mail.password"}

#: What a secret reads as over the API.  Writing it back changes nothing, so a
#: read-modify-write of the whole configuration cannot blank a password.
REDACTED = "\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022"


def redact(data: dict) -> dict:
    """A copy of ``config.as_dict()`` with the secrets masked."""
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in data.items()}
    for dotted in SECRETS:
        section, _, name = dotted.partition(".")
        values = out.get(section)
        if isinstance(values, dict) and name in values:
            values[name] = REDACTED if values[name] else ""
    return out

#: Settings the running frame picks up at once.  Everything else is written to
#: the config file and takes effect when the frame restarts, and the page says
#: so rather than leaving the owner to wonder why nothing happened.
LIVE_SECTIONS = {"viewer", "slideshow", "geo", "power", "motion", "health", "network",
                 "sync", "mail", "upload", "guest", "updates", "mcp"}
LIVE_KEYS = {
    "display.brightness", "display.background",
    "library.subfolder", "logging.level",
    # Read when the picture is published rather than when the bridge starts,
    # so changing any of them takes effect on the next picture.
    "mqtt.publish_image", "mqtt.image_width", "mqtt.image_quality",
}

def needs_restart(key: str) -> bool:
    """True when only a fresh process will pick this setting up.

    One answer, used by the running frame to decide what to put in
    ``restart_required``, by the settings page to badge the control, and by the
    reference to mark the row -- so the three can never disagree about which
    settings a restart is for.
    """
    section = key.split(".", 1)[0]
    return not (section in LIVE_SECTIONS or key in LIVE_KEYS)


#: What a number may be, where the type alone cannot say: (minimum, maximum),
#: either end None for "no bound".  These are not taste, they are the range in
#: which the frame still works -- an interval of zero is a busy loop, a Ken
#: Burns zoom below 1 is a division by zero, a negative transition time runs
#: the fade backwards.  ``Config.set`` clamps to them, so a value out of range
#: arrives as a log line rather than as a crash in the render loop.
LIMITS: dict[str, tuple[float | None, float | None]] = {
    "slideshow.interval": (1.0, 86400.0),
    "slideshow.transition_time": (0.0, 30.0),
    "slideshow.kenburns_zoom": (1.0, 3.0),
    "slideshow.recent_days": (1, None),
    "slideshow.reshuffle_after": (1, None),
    "slideshow.video_max_seconds": (0.0, None),
    "display.fps_limit": (1.0, 240.0),
    "display.brightness": (0.0, 1.0),
    "display.rotate": (0, 359),
    "viewer.text_size": (6, 512),
    "viewer.text_opacity": (0.0, 1.0),
    "viewer.text_scrim": (0.0, 1.0),
    "viewer.text_seconds": (0.0, None),
    "viewer.peek_seconds": (0.0, 3600.0),
    "viewer.clock_size": (6, 512),
    "viewer.clock_opacity": (0.0, 1.0),
    "viewer.blur_amount": (0.0, None),
    "viewer.blur_zoom": (1.0, 3.0),
    "viewer.blur_dim": (0.0, 1.0),
    "viewer.upscale_limit": (1.0, 10.0),
    "viewer.max_decode_megapixels": (0.0, 1000.0),
    "library.rescan_interval": (0.0, None),
    "library.prune_max_fraction": (0.0, 1.0),
    "http.port": (1, 65535),
    "sync.gui_port": (1, 65535),
    "sync.versioning_days": (0, 3650),
    "mail.port": (1, 65535),
    "mail.check_minutes": (1.0, 1440.0),
    "upload.max_file_mb": (1, 10000),
    "mqtt.port": (1, 65535),
    "mqtt.publish_interval": (1.0, None),
    "mqtt.image_width": (64, 4096),
    "mqtt.image_quality": (1, 100),
    "health.interval": (5.0, None),
    "motion.pin": (0, 27),
    "motion.idle_minutes": (0.0, 1440.0),
    "motion.manual_minutes": (0.0, 1440.0),
    "network.interval": (10.0, None),
    "network.failures": (1, None),
    "network.attempts": (1, None),
    "network.timeout": (1.0, None),
    "network.cooldown": (0.0, None),
    "network.settle": (0.0, None),
    "network.reboot_after_hours": (0.0, None),
    "network.reboot_if_seen_minutes": (0.0, None),
}

#: What a mouse button may do.  Removing a picture and quitting are left out:
#: a click is too easy to make by accident.
MOUSE_ACTIONS = ["next", "previous", "pause", "display_toggle", "info_toggle",
                 "clock_toggle", "none"]

#: Explicit control choices, where the type alone cannot say.
CHOICES: dict[str, list[str]] = {
    "display.backend": ["auto", "kms", "headless"],
    "viewer.fit": ["auto", "cover", "contain", "blur", "mat"],
    "viewer.fit_close": ["cover", "blur", "contain"],
    "viewer.text_justify": ["L", "C", "R"],
    "viewer.text_background": ["gradient", "box"],
    "viewer.clock_background": ["none", "box"],
    "viewer.clock_position": ["TL", "TC", "TR", "BL", "BC", "BR"],
    "logging.level": ["DEBUG", "INFO", "WARNING", "ERROR"],
    "sync.folder_type": ["sendreceive", "receiveonly", "sendonly"],
    "mail.security": ["ssl", "starttls"],
    "mail.after_fetch": ["keep", "delete"],
    "viewer.mat_light": ["lamp", "top_left", "even"],
    "slideshow.kenburns_style": ["zoom", "pan"],
    "input.mouse_left": MOUSE_ACTIONS,
    "input.mouse_right": MOUSE_ACTIONS,
}

#: Controls that need a list of options built at runtime.
DYNAMIC: dict[str, str] = {
    "slideshow.transition": "transition",
    "slideshow.transition_choices": "transitions",
    "slideshow.order": "order",
    "viewer.fit_choices": "fits",
    "viewer.mat_style": "mat-styles",
    "viewer.mat_light": "mat-light",
    "slideshow.kenburns_style": "kenburns-styles",
    "viewer.show_text": "caption-fields",
    "viewer.text_separator": "separator",
    "viewer.text_background": "text-backgrounds",
    "viewer.clock_background": "clock-backgrounds",
    "geo.detail": "geo-detail",
    "geo.key_order": "address-keys",
    "library.subfolder": "folders",
    "display.rotate": "rotate",
    "sync.folder_type": "sync-directions",
    "mail.security": "mail-security",
    "mail.after_fetch": "mail-after",
    "viewer.locale": "locales",
    "input.mouse_left": "mouse-actions",
    "input.mouse_right": "mouse-actions",
}

#: Fields nobody should meet before the ones that matter.
ADVANCED = {
    "display.device", "display.connector", "display.vsync", "display.background",
    "slideshow.shuffle", "slideshow.paused",
    "viewer.text_margin_x", "viewer.text_margin_y", "viewer.text_opacity",
    "viewer.overlay_image", "viewer.clock_extra_file", "viewer.blur_zoom",
    "viewer.max_decode_megapixels", "viewer.shrink_oversized",
    "library.database", "library.deleted_folder", "library.follow_links",
    "sync.folder_id", "sync.folder_label", "sync.gui_port",
    "mail.port", "mail.security", "mail.mailbox", "upload.max_file_mb",
    "library.prune_max_fraction",
    "geo.cache",
    "mqtt.discovery_prefix", "mqtt.topic_prefix", "mqtt.tls_ca",
    "mqtt.tls_insecure", "mqtt.publish_interval",
    "mqtt.image_width", "mqtt.image_quality",
    "http.host", "http.cors_origins", "http.allowed_hosts",
    "input.gpio_pull_up", "input.keymap",
    "motion.active_high",
    "logging.file", "logging.journald",
    "health.interval", "health.disk_path",
    "network.interface", "network.attempts", "network.timeout",
    "network.settle", "network.cooldown",
}


# --------------------------------------------------------------------------
# Building the schema
# --------------------------------------------------------------------------

def _label(section: str, name: str) -> str:
    for key in (f"{section}.{name}", name):
        if key in LABELS:
            return LABELS[key]
    words = name.replace("_", " ").strip()
    return words[:1].upper() + words[1:]


def _type_of(annotation: Any) -> tuple[str, bool]:
    """(kind, nullable) from a resolved type hint."""
    nullable = False
    args = get_args(annotation)
    if get_origin(annotation) is not None and type(None) in args:
        nullable = True
        rest = [a for a in args if a is not type(None)]
        if len(rest) == 1:
            annotation = rest[0]
            args = get_args(annotation)

    origin = get_origin(annotation)
    if origin is dict or annotation is dict:
        return "json", nullable
    if origin in (list, tuple) or annotation is list:
        inner = args[0] if args else str
        if get_origin(inner) in (list, tuple):
            return "json", nullable          # list of lists: geo.key_order
        if inner in (int, float):
            return "numbers", nullable
        return "csv", nullable
    if annotation is bool:
        return "bool", nullable
    if annotation is int:
        return "int", nullable
    if annotation is float:
        return "number", nullable
    return "text", nullable


def _options() -> dict[str, list[dict[str, str]]]:
    """The option lists the dynamic controls need, built once."""
    from .gfx import transitions
    from .gfx.overlays import CAPTION_FIELDS, CLOCK_BACKGROUNDS, TEXT_BACKGROUNDS
    from .library.playlist import ORDER_MODES
    from .media.geocode import DETAIL_LABELS, NOMINATIM_KEYS
    from .media.mat import LIGHT_LABELS, LIGHTS, STYLE_LABELS, STYLES
    from .media.prepare import AUTO_FITS

    def pairs(items):
        return [{"name": n, "label": label} for n, label in items]

    order_labels = {
        "shuffle": "Shuffle — every picture once per round",
        "random": "Random — no memory, may repeat",
        "date_desc": "Newest first",
        "date_asc": "Oldest first",
        "name": "By file name",
        "folder": "By folder",
        "recent": "Most recently taken first",
        "least_played": "Least shown first",
    }
    fit_labels = {
        "mat": "In a mat (passepartout)",
        "blur": "Whole, on a blurred copy of itself",
        "contain": "Whole, on the background colour",
        "cover": "Cropped to fill the screen",
    }
    return {
        "transition": pairs([("random", "random"), *((n, n) for n in transitions.names())]),
        "transitions": pairs((n, n) for n in transitions.names()),
        "order": pairs((n, order_labels.get(n, n)) for n in ORDER_MODES),
        "fits": pairs((n, fit_labels[n]) for n in AUTO_FITS),
        "mat-styles": pairs((n, STYLE_LABELS.get(n, n)) for n in STYLES),
        "mat-light": pairs((n, LIGHT_LABELS[n]) for n in LIGHTS),
        "kenburns-styles": pairs([("zoom", "Slow zoom into the picture"),
                                  ("pan", "Pan across the whole picture, like the old picframe")]),
        "caption-fields": pairs(CAPTION_FIELDS),
        "text-backgrounds": pairs(TEXT_BACKGROUNDS),
        "clock-backgrounds": pairs(CLOCK_BACKGROUNDS),
        "geo-detail": pairs(DETAIL_LABELS.items()),
        "separator": pairs([("  ·  ", "Dot  ·"), (" – ", "Dash  –"),
                            (", ", "Comma  ,"), ("\n", "One per line")]),
        "rotate": pairs([("0", "Upright"),
                         ("90", "Portrait \u2014 monitor turned clockwise"),
                         ("270", "Portrait \u2014 monitor turned anticlockwise"),
                         ("180", "Upside down")]),
        "mail-security": pairs([
            ("ssl", "SSL \u2014 port 993"),
            ("starttls", "STARTTLS \u2014 port 143"),
        ]),
        "mail-after": pairs([
            ("keep", "Keep the mail in the mailbox"),
            ("delete", "Delete the mail once its pictures are on the frame"),
        ]),
        "mouse-actions": pairs([
            ("next", "Next picture"),
            ("previous", "Previous picture"),
            ("pause", "Pause or resume"),
            ("display_toggle", "Screen on or off"),
            ("info_toggle", "Show or hide the caption"),
            ("clock_toggle", "Show or hide the clock"),
            ("none", "Nothing"),
        ]),
        "sync-directions": pairs([
            ("sendreceive", "Send & receive \u2014 two-way"),
            ("receiveonly", "Receive only \u2014 the frame never sends a change"),
            ("sendonly", "Send only \u2014 the frame hands pictures out"),
        ]),
        # Every address key Nominatim is known to return, grouped the way the
        # tiers editor offers them.
        "address-keys": [{"name": key, "label": f"{key} — {group.lower()}"}
                         for group, keys in NOMINATIM_KEYS for key in keys],
        "folders": [],
        # Filled in by the web server, which asks the system what is built;
        # empty here so a schema built without it still draws a menu.
        "locales": [],
    }


# --------------------------------------------------------------------------
# The front door: jobs, not fields
# --------------------------------------------------------------------------
# Seventy-odd settings in twelve sections is the right thing to *have* and the
# wrong thing to be *shown*.  Nobody arrives at a picture frame wanting to edit
# `viewer.mat_outer_border`; they arrive wanting a wider board.  So the page
# opens on a dozen jobs, each holding the three to five settings that job
# actually needs, with a sentence saying what the frame is doing now.
#
# This is a hand-written list, and hand-written lists go stale — which is why
# nothing is hidden behind it.  Every setting stays reachable through the full
# list, the tests below hold every key here against the real dataclasses, and
# a section no job claims turns into a link of its own automatically.


def _n(value, digits: int = 1) -> str:
    """A number as a person writes it: 35, 2.5, 10.75 — never 35.0."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    text = f"{number:.{digits}f}".rstrip("0").rstrip(".")
    return text or "0"


def _ratio(value) -> str:
    """0.85, 1.0 — a fraction always reads as one, never as a bare integer."""
    try:
        text = f"{float(value):.2f}".rstrip("0")
    except (TypeError, ValueError):
        return str(value)
    return text + "0" if text.endswith(".") else text


def _cap(text: str) -> str:
    """First letter up, the rest left alone — `str.capitalize` eats GPIO."""
    return text[:1].upper() + text[1:]


def _list(values, limit: int = 3) -> str:
    values = [str(v) for v in (values or []) if str(v).strip()]
    if not values:
        return ""
    if len(values) <= limit:
        return ", ".join(values)
    return f"{', '.join(values[:limit])} and {len(values) - limit} more"


ORDER_SHORT = {
    "shuffle": "shuffle, every picture once",
    "random": "random, may repeat",
    "date_desc": "newest first",
    "date_asc": "oldest first",
    "name": "by file name",
    "folder": "by folder",
    "recent": "most recently taken first",
    "least_played": "least shown first",
}

FIT_SHORT = {
    "auto": "Automatic",
    "mat": "Always in a mat",
    "blur": "Always on a blurred copy",
    "contain": "Always whole, on the background",
    "cover": "Always cropped to fill",
}

JUSTIFY_SHORT = {"L": "left", "C": "centred", "R": "right"}


def _state_pacing(c) -> str:
    s = c.slideshow
    bits = [f"{_n(s.interval)} seconds each",
            f"{s.transition} over {_n(s.transition_time)} s",
            ORDER_SHORT.get(s.order, s.order)]
    return ("paused · " if s.paused else "") + " · ".join(bits)


def _state_framing(c) -> str:
    v = c.viewer
    bits = [FIT_SHORT.get(v.fit, v.fit)]
    if v.fit == "auto":
        does = [{"mat": "mats", "blur": "blurs behind", "contain": "letterboxes",
                 "cover": "crops"}.get(f, f) for f in (v.fit_choices or ["mat"])]
        bits.append(f"{' or '.join(does)} a mismatched shape")
    s = c.slideshow
    if s.kenburns and s.kenburns_style == "pan":
        # Overrides the layout, so it has to be the first thing said.
        return "Ken Burns across the whole picture · no mats while it is on"
    if v.fit in ("auto", "mat"):
        board = f"{v.mat_outer_border} px board"
        if v.mat_texture:
            board += " with paper grain"
        bits.append(board)
    if s.kenburns:
        bits.append("slow Ken Burns zoom")
    return " · ".join(bits)


def _state_captions(c) -> str:
    v = c.viewer
    written = [CAPTION_SHORT.get(name, name) for name in (v.show_text or [])]
    if not written:
        return "Nothing written over the picture"
    # `text_seconds: 0` is a frame that writes nothing until it is asked to,
    # which is a different frame from one whose caption lasts 16 seconds --
    # and the card has to say which of the two this is.
    when = (f"up for {_n(v.text_seconds)} s" if v.text_seconds > 0
            else "only when asked for")
    return (f"{_list(written, 4)} — {JUSTIFY_SHORT.get(v.text_justify, v.text_justify)}, "
            f"{v.text_size} px, {when}")


def _state_library(c) -> str:
    lib = c.library
    bits = [_list(lib.picture_folders) or "no folder set"]
    if lib.usb_stick:
        bits.append("a USB stick when one is in")
    if lib.subfolder:
        bits.append(f"only {lib.subfolder}")
    bits.append("videos included" if lib.include_videos else "photographs only")
    bits.append("watching for new files" if lib.watch
                else f"rescan every {_n(lib.rescan_interval / 60)} min")
    return " · ".join(bits)


#: How a folder direction reads in a sentence.
SYNC_DIRECTION_SHORT = {
    "sendreceive": "two-way",
    "receiveonly": "incoming only",
    "sendonly": "outgoing only",
}


def _state_sync(c) -> str:
    """What Syncthing is set to do — from the configuration alone.

    Deliberately says nothing about whether Syncthing is installed, running or
    paired: this sentence is built every time the settings page is drawn, and
    asking another program over the network on every draw is how a settings
    page becomes slow. The card's own panel asks, once it is open.
    """
    sync = c.sync
    if not sync.enabled:
        return "Off \u2014 photographs arrive some other way"
    import os as _os

    folders = c.library.picture_folders or []
    where = sync.folder_path or (folders[0] if folders else "~/Pictures")
    bits = [_os.path.basename(str(where).rstrip("/")) or str(where),
            SYNC_DIRECTION_SHORT.get(sync.folder_type, sync.folder_type)]
    bits.append(f"deleted files kept {sync.versioning_days} days"
                if sync.versioning_days else "no trash can")
    return "On \u00b7 " + " \u00b7 ".join(bits)


def _state_mail(c) -> str:
    """Who may send, how often the frame looks, and where the pictures go."""
    from .mail import missing, sender_entries

    m = c.mail
    if not m.enabled:
        return "Off \u2014 pictures do not come by mail"
    gaps = missing(c)
    if gaps:
        return "On \u00b7 still missing " + " and ".join(
            [", ".join(gaps[:-1]), gaps[-1]] if len(gaps) > 1 else gaps)
    entries = sender_entries(m.senders)[0]
    who = "anybody" if "*" in entries else _list(entries, 2)
    bits = [f"from {who}", f"every {_n(m.check_minutes)} min",
            f"into {m.save_to.strip('/') or 'the picture folder'}"]
    if m.after_fetch == "delete":
        bits.append("mail deleted afterwards")
    return "On \u00b7 " + " \u00b7 ".join(bits)


def _state_upload(c) -> str:
    """Whether uploads are on, where they go and how big a file may be."""
    u = c.upload
    if not u.enabled:
        return "Off \u2014 pictures cannot be put on the frame from the web page"
    bits = [f"into {u.save_to.strip('/') or 'the picture folder'}",
            f"up to {_n(u.max_file_mb)} MB a file"]
    if not (c.http.auth_user or ""):
        bits.append("no password on the web interface")
    return "On \u00b7 " + " \u00b7 ".join(bits)


def _state_guest(c) -> str:
    """Whether guests have a page, what they can do, and what they can reach."""
    if not c.guest.enabled:
        return "Off \u2014 guests cannot add photos"
    bits = ["guests can add photos" + (" and pause the slideshow"
                                       if c.guest.allow_controls else "")]
    if not (c.http.auth_user or ""):
        bits.append("no password on the web interface, so they can open the settings too")
    return "On \u00b7 " + " \u00b7 ".join(bits)


def _state_backup(_c) -> str:
    """The panel says how the last one went; that is not a setting."""
    return "pictures and settings, on a USB stick or through Syncthing"


def _state_video(c) -> str:
    s = c.slideshow
    if not c.library.include_videos:
        return "No videos in the library"
    bits = ["plays to the end" if not s.video_max_seconds
            else f"cut off after {_n(s.video_max_seconds)} s"]
    bits.append("repeats until the interval is up" if s.video_loop else "never repeats")
    bits.append("silent" if s.video_mute else "with sound")
    return _cap(" · ".join(bits))


def _state_sleep(c) -> str:
    p = c.power
    if not p.enabled or (not p.schedule and not p.dim_schedule):
        return "On all day — no schedule set, no dimming"
    off = sum(len(v if isinstance(v, list) else [v]) for v in (p.schedule or {}).values())
    bits = []
    bits.append(f"{off} off period{'' if off == 1 else 's'}" if off else "never turns off")
    bits.append(f"{len(p.dim_schedule)} dimming step"
                f"{'' if len(p.dim_schedule) == 1 else 's'}"
                if p.dim_schedule else "no dimming")
    return _cap(" · ".join(bits))


def _state_motion(c) -> str:
    m = c.motion
    if not m.enabled:
        return "Off \u2014 the screen follows the schedule only"
    idle = float(m.idle_minutes or 0)
    tail = ("only turns the screen on" if idle <= 0
            else f"screen off after {_n(idle)} quiet minute{'' if idle == 1 else 's'}")
    return f"On \u00b7 sensor on GPIO {m.pin} \u00b7 {tail}"


def _state_screen(c) -> str:
    d = c.display
    turn = {0: "Upright", 90: "Portrait (turned clockwise)",
            270: "Portrait (turned anticlockwise)",
            180: "Upside down"}.get(int(d.rotate or 0), f"{d.rotate}°")
    backend = {"auto": "automatic backend", "kms": "kms backend",
               "headless": "no screen — headless"}.get(d.backend, d.backend)
    mode = d.mode.strip() if d.mode else ""
    second = None
    if getattr(d, "second_screen", False) and screens.screen_number() != 2:
        second = f"second screen on, its page on port {screens.second_port(c)}"
    return " · ".join(filter(None, [
        mode or None, turn, f"brightness {_ratio(d.brightness)}", backend, second,
    ]))


def _state_places(c) -> str:
    g = c.geo
    if not g.enabled:
        return "Off — captions name no places"
    from .media.geocode import DETAIL_LABELS
    detail = DETAIL_LABELS.get(g.detail, g.detail)
    detail = detail.split("—")[-1].strip().lower()
    language = LANGUAGE_NAMES.get((g.language or "").lower(), g.language)
    bits = ["On", language, detail]
    if g.suppress:
        bits.append(f"{_list(g.suppress, 2)} hidden")
    if not g.contact:
        bits.append("no contact address — lookups will fail")
    return " · ".join(bits)


def _state_ha(c) -> str:
    m = c.mqtt
    if not m.enabled:
        return "Off — the frame announces nothing"
    where = f"{m.host or 'no broker set'}:{m.port}"
    return f"Announced as “{m.device_name}” · {where}"


def _state_buttons(c) -> str:
    i = c.input
    pins = len(i.gpio_buttons or {})
    on = [name for name, live in (("touchscreen", i.touch), ("keyboard", i.keyboard),
                                  ("mouse", i.mouse),
                                  (f"{pins} GPIO button{'' if pins == 1 else 's'}",
                                   bool(pins))) if live]
    tail = ("any press wakes the screen" if i.wake_on_input
            else "a press does not wake the screen")
    if not on:
        return f"Nothing connected · {tail}"
    return _cap(f"{_list(on, 4)} · {tail}")


#: The caption elements, said in as few words as a summary line can spare.
CAPTION_SHORT = {
    "title": "Title", "caption": "Caption", "name": "File name",
    "date": "Date taken", "location": "Place", "folder": "Folder",
    "camera": "Camera", "exposure": "Exposure",
}

#: Enough of the languages Nominatim answers in to keep a summary readable.
LANGUAGE_NAMES = {
    "en": "English", "de": "German", "fr": "French", "it": "Italian",
    "es": "Spanish", "pt": "Portuguese", "nl": "Dutch", "pl": "Polish",
    "sv": "Swedish", "da": "Danish", "nb": "Norwegian", "fi": "Finnish",
    "cs": "Czech", "tr": "Turkish", "ru": "Russian", "ja": "Japanese",
    "zh": "Chinese",
}


#: One entry per card on the settings page, in the order they are shown.
#: ``section`` is only where the "everything else in this area" link goes.
JOBS = [
    {"name": "pacing", "kicker": "Pacing", "title": "How fast pictures change",
     "section": "slideshow", "state": _state_pacing,
     "fields": ["slideshow.interval", "slideshow.transition",
                "slideshow.transition_time", "slideshow.order"]},
    {"name": "framing", "kicker": "Framing", "title": "How a picture sits on screen",
     "section": "viewer", "state": _state_framing,
     "fields": ["viewer.fit", "viewer.fit_choices", "viewer.fit_close", "viewer.mat_style",
                "viewer.mat_outer_border", "viewer.mat_outer_color",
                "viewer.mat_texture", "viewer.mat_light", "viewer.mat_videos",
                "viewer.mat_spread_pairs",
                "slideshow.kenburns", "slideshow.kenburns_style"]},
    {"name": "captions", "kicker": "Captions", "title": "What is written over the picture",
     "section": "viewer", "state": _state_captions,
     "fields": ["viewer.show_text", "viewer.text_size", "viewer.text_seconds",
                "viewer.peek_seconds", "viewer.text_justify",
                "viewer.text_background", "viewer.text_scrim",
                "viewer.date_format", "viewer.locale", "viewer.pause_qr"]},
    {"name": "library", "kicker": "Library", "title": "Where the photographs come from",
     "section": "library", "state": _state_library,
     "fields": ["library.picture_folders", "library.usb_stick", "library.subfolder",
                "library.include_videos", "library.watch"]},
    {"name": "sync", "kicker": "Syncthing",
     "title": "Getting photographs onto the frame",
     "section": "sync", "state": _state_sync,
     # Deliberately no sync.enabled here: the card carries a panel that
     # switches Syncthing on and off with the state in front of you, and a
     # bare checkbox beside it would be a second, quieter way to do the same
     # thing. It is still in the full list, like every other setting.
     "fields": ["sync.folder_path", "sync.folder_type",
                "sync.versioning_days", "sync.gui_lan"]},
    {"name": "mail", "kicker": "Mail", "title": "Pictures sent by email",
     "section": "mail", "state": _state_mail,
     "fields": ["mail.enabled", "mail.host", "mail.username", "mail.password",
                "mail.senders", "mail.after_fetch"]},
    {"name": "upload", "kicker": "Upload", "title": "Pictures put on the frame from this page",
     "section": "upload", "state": _state_upload,
     "fields": ["upload.enabled", "upload.save_to", "upload.max_file_mb"]},
    {"name": "guest", "kicker": "Guests", "title": "Photos that visitors add with their phone",
     "section": "guest", "state": _state_guest,
     "fields": ["guest.enabled", "guest.allow_controls"]},
    # No settings: the page is the panel that talks to picframe3.backup.
    {"name": "backup", "kicker": "Backup", "title": "A copy of your frame",
     "section": "library", "state": _state_backup, "fields": [],
     "prose": "Your pictures, your settings and what the frame has learned about "
              "the pictures, so that everything comes back if the SD card ever "
              "fails."},
    {"name": "video", "kicker": "Video", "title": "How a video clip plays",
     "section": "slideshow", "state": _state_video,
     "fields": ["slideshow.video_max_seconds", "slideshow.video_loop",
                "slideshow.video_mute"]},
    {"name": "sleep", "kicker": "Sleep", "title": "When the screen turns off",
     "section": "power", "state": _state_sleep,
     "fields": ["power.enabled", "power.schedule", "power.dim_schedule"]},
    {"name": "motion", "kicker": "Motion", "title": "On when somebody is in the room",
     "section": "motion", "state": _state_motion,
     "fields": ["motion.enabled", "motion.pin", "motion.idle_minutes",
                "motion.manual_minutes"]},
    {"name": "screen", "kicker": "Screen", "title": "The panel itself",
     "section": "display", "state": _state_screen,
     "fields": ["display.mode", "display.backend", "display.rotate",
                "display.brightness", "display.second_screen"]},
    {"name": "places", "kicker": "Places", "title": "Naming where a photo was taken",
     "section": "geo", "state": _state_places,
     "fields": ["geo.enabled", "geo.contact", "geo.language", "geo.detail",
                "geo.suppress"]},
    {"name": "ha", "kicker": "Home Assistant", "title": "Control from elsewhere",
     "section": "mqtt", "state": _state_ha,
     "fields": ["mqtt.enabled", "mqtt.host", "mqtt.username", "mqtt.password",
                "mqtt.device_name"]},
    {"name": "buttons", "kicker": "Buttons", "title": "Touch, keys and GPIO",
     "section": "input", "state": _state_buttons,
     "fields": ["input.touch", "input.keyboard", "input.mouse",
                "input.mouse_left", "input.mouse_right",
                "input.gpio_buttons", "input.wake_on_input"]},
]


def jobs(config) -> list[dict[str, Any]]:
    """The cards on the front of the settings page, each with its own summary.

    The summary is built here rather than in the browser so that one sentence
    about, say, what ``fit: auto`` currently does cannot say one thing on the
    page and another in the docs.
    """
    out = []
    second = screens.screen_number() == 2
    for job in JOBS:
        fields_ = list(job["fields"])
        if second:
            # Screen 2 of two leaves these to screen 1 (picframe3.screens),
            # so its page does not offer them.
            fields_ = [f for f in fields_ if not screens.screen_one_only(f)]
            if not fields_ or job["section"] in screens.SCREEN_ONE_SECTIONS:
                continue
        try:
            state = job["state"](config)
        except Exception:                      # a summary must never break the page
            state = ""
        out.append({"name": job["name"], "kicker": job["kicker"],
                    "title": job["title"], "section": job["section"],
                    "fields": fields_, "state": state,
                    "prose": job.get("prose", "")})
    return out



def schema(config, extra_options: dict[str, Any] | None = None) -> dict[str, Any]:
    """Every setting, with enough about each to draw a control for it."""
    import typing

    sections = []
    second = screens.screen_number() == 2
    for section in fields(type(config)):
        obj = getattr(config, section.name)
        if not is_dataclass(obj):
            continue
        if second and section.name in screens.SCREEN_ONE_SECTIONS:
            continue
        hints = typing.get_type_hints(type(obj))
        entries = []
        for f in fields(obj):
            dotted = f"{section.name}.{f.name}"
            if second and dotted in screens.SCREEN_ONE_KEYS:
                continue
            kind, nullable = _type_of(hints.get(f.name, f.type))
            if dotted in CHOICES:
                kind = "select"
            widget = DYNAMIC.get(dotted)
            if widget in ("transition", "separator", "geo-detail", "rotate", "mouse-actions",
                          "sync-directions", "mail-security", "mail-after", "locales"):
                kind = "select"
            elif widget in ("transitions", "fits", "caption-fields"):
                kind = "pick"
            elif widget == "mat-styles":
                kind = "pick-string"
            elif widget == "order":
                kind = "select"
            elif widget == "address-keys":
                kind = "tiers"
            elif widget == "folders":
                kind = "datalist"
            if dotted in SECRETS:
                kind = "secret"

            default = f.default
            if default is MISSING and f.default_factory is not MISSING:  # type: ignore[misc]
                default = f.default_factory()                            # type: ignore[misc]
            live = not needs_restart(dotted)
            entries.append({
                "key": dotted,
                "name": f.name,
                "label": _label(section.name, f.name),
                "kind": kind,
                "nullable": nullable,
                "value": None if dotted in SECRETS else getattr(obj, f.name),
                "is_set": bool(getattr(obj, f.name)) if dotted in SECRETS else None,
                "default": None if dotted in SECRETS else default,
                "note": UI_NOTES.get(dotted, NOTES.get(dotted, "")),
                # A setting can have both: CHOICES is what the frame will
                # *accept* (so a value typed into the config file or sent over
                # MQTT is checked), a dynamic option list is how it should be
                # *offered*. The browser draws the option list when there is
                # one, or it would show the bare internal name.
                "choices": None if widget else CHOICES.get(dotted),
                "options": DYNAMIC.get(dotted),
                "ordered": dotted == "viewer.show_text",
                "live": live,
                "advanced": dotted in ADVANCED,
            })
        sections.append({
            "name": section.name,
            "label": SECTION_LABELS.get(section.name, section.name.title()),
            "prose": SECTION_PROSE.get(section.name, ""),
            "fields": entries,
        })
    options = _options()
    options.update(extra_options or {})
    if not options.get("locales"):
        # The web server builds this off the event loop and passes it in; any
        # other caller gets the same menu built here.
        from . import locales

        options["locales"] = locales.options(config.viewer.locale,
                                             config.viewer.date_format)
    return {"sections": sections, "options": options, "jobs": jobs(config)}
