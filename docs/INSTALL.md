# Installing picframe3 on a Raspberry Pi

**Four steps, about twenty minutes, most of it downloads.**

There is no compositor to install, no X compatibility layer, no autostart file
to write, no console autologin to enable and no `.service` file to paste into
an editor. picframe3 renders through EGL straight onto DRM/KMS, so it owns the
screen and starts before anyone logs in.

---

## What you need

- Raspberry Pi 4, 400 or 5 *(see [which Raspberry Pi](#which-raspberry-pi))*
- A microSD card, 16 GB or larger
- A display on HDMI, or an official DSI panel
- A network connection for the first few minutes

---

## Step 1 — Write the card

Use **Raspberry Pi Imager**.

1. **Choose device:** your Pi model.
2. **Choose OS:** Raspberry Pi OS (other) → **Raspberry Pi OS Lite (64-bit)**.
   Lite is the right image. picframe3 draws to the screen itself, so a desktop
   would only take memory and get in the way.
3. Click the gear / **Edit settings**:
   - **hostname:** `frame` — the frame's page will then be at `http://frame.local:9000/`
   - **username and password** — this guide assumes `pi`
   - your **Wi-Fi** network and country
   - **Enable SSH** on the Services tab
4. Write the card, put it in the Pi, connect the display, power it on, wait two
   minutes.

---

## Step 2 — Install

```bash
ssh pi@frame.local
curl -fsSL https://raw.githubusercontent.com/sapnho/Digital-Picture-Frame-Pi-2026/main/packaging/install.sh | bash
```

*(Prefer to read it first? `curl -fsSL … -o install.sh && less install.sh && bash install.sh`.)*

The script works out where to get the source: from a source tree it is sitting
in (a clone, an unpacked release), or — as here, piped from the web with no
script on disk — by downloading the repository itself.

The installer fetches the libraries, creates a virtual environment, installs
picframe3, puts you in the `video`, `render` and `input` groups, tidies the
boot options so no console text appears over the picture, and then asks you a
short series of questions:

```
1. This machine            confirms the Pi model and the display it found
2. Where your pictures are
3. Getting photographs onto the frame   Syncthing, a file share, or both
4. Controlling it from your phone       the web interface and its port
5. Home Assistant                       optional MQTT
6. How it should look                   interval, transition, mats,
                                        Ken Burns, clock, night-time off
7. Date and time language               month and day names in your language
8. Place names                          optional GPS → place names
9. Starting automatically               the systemd service
```

Every question has a default in brackets — holding Return down is a valid way
to use it. Nothing is destructive, and `picframe3 setup` re-runs it any time.

**Changing one thing later.** Once the frame is set up, `picframe3 setup` does
not ask everything again. It lists the parts with what is set now and asks
which one to change:

```
    1  Picture folder                       ~/Pictures
    2  Getting photographs onto the frame   Syncthing
    3  Web interface                        on, port 9000
    4  Home Assistant                       homeassistant.local as “Picture Frame”
    5  How it should look                   12 s · fade · screen off 23:00–07:00
    6  Date and time language               Deutsch (de_DE)
    7  Place names                          off
    8  Everything, one question after another
```

Type `6` (or several, like `2,6`) and only those questions come. Every default
is the current value, so Return keeps what is there. If something changed, the
setup saves it, builds a new date language if one was chosen, and offers to
restart the frame. To skip the list, name the part: `picframe3 setup dates`
(also `pictures`, `copying`, `web`, `mqtt`, `look`, `geo`, `all`).

**Then reboot**, so the group membership takes effect:

```bash
sudo reboot
```

<details>
<summary>Installing by hand instead</summary>

```bash
sudo apt update
sudo apt install -y --no-install-recommends \
  python3-venv python3-dev gcc \
  libegl1 libgles2 libgbm1 libdrm2 \
  fonts-dejavu-core libraqm0 fonts-noto-core fonts-noto-cjk \
  python3-gi gir1.2-gst-plugins-base-1.0 \
  gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-libav

sudo usermod -aG video,render,input "$USER"

python3 -m venv --system-site-packages ~/.local/share/picframe3/venv
~/.local/share/picframe3/venv/bin/pip install \
  "git+https://github.com/sapnho/Digital-Picture-Frame-Pi-2026#egg=picframe3[all]"
sudo ln -sfn ~/.local/share/picframe3/venv/bin/picframe3 /usr/local/bin/picframe3

picframe3 setup
sudo reboot
```

picframe3 is installed **from the repository**, not from PyPI — there is no
`picframe3` package there, and `pip install picframe3` answers 404.

`--system-site-packages` matters: it lets the virtual environment see the
apt-installed PyGObject, which is how GStreamer is reached. Building PyGObject
inside the venv needs a toolchain and takes a long time on a Pi.

`python3-dev` and `gcc` are needed because `evdev` — the keyboard and
touchscreen support — is published as source only and is compiled during the
install.

Do not skip `picframe3 setup`: besides writing the configuration it installs
the systemd unit, the udev rule that makes `/dev/input/event*` readable by the
`input` group, the udev rule that mounts a USB stick at `/media/usb`, the polkit rule that lets the frame reconnect its own Wi-Fi,
and the two oneshot units that let the settings page switch Syncthing on and
off without the frame ever having any other way to run something as root.
</details>

---

## Step 3 — Add pictures and index them

Question 3 of the setup offered two ways of getting photographs onto the
frame, and you can have both. A third, by mail, is switched on later on the
settings page.

**Syncthing** pairs the frame with your phone, your Mac, your PC or a NAS once
and then keeps a folder in step by itself — a photograph taken this afternoon
is on the wall this afternoon, wherever you took it. Nothing passes through
anybody else's server; the devices talk to each other directly. After the
setup, the frame prints its own device id and the address of Syncthing's page
on it:

```
http://frame.local:8384/
```

To pair, add that device id in Syncthing on the other machine (Actions → Show
ID gives you its id in return), or paste the other machine's id into the
frame's settings page under **Getting photographs onto the frame** — the same
card shows what Syncthing is doing, and can install it later if you said no
during the setup. Then accept the shared folder on the other side.

The frame's folder is **send & receive** by default, which means a photograph
you Remove on the frame is removed from the phone that sent it as well.
There are two safety nets under that: Syncthing keeps its own copy of anything
deleted for 30 days (`.stversions` inside the picture folder), and the frame's
own **Removed** tab can put a picture back. If you would rather the frame
never sent anything back at all, set **Which way photographs travel** to
*Receive only*.

**A file share** makes the frame appear in Finder or Explorer, so you can drag
a folder onto it while you are on the same network:

- **macOS:** Finder → Go → Connect to Server → `smb://frame.local/Pictures`
  The share is set up with Samba's `fruit` layer, so Finder's metadata goes
  into extended attributes rather than into a `._DSC1234.jpg` beside every
  photograph. `Pictures` is the only share the frame offers: Debian's Samba
  otherwise hands a guest an empty share named after the account it was
  mapped to — usually `nobody` — and the setup switches that off.
- **Windows:** Explorer → `\\frame\Pictures`

**By mail** is for the people who will never install Syncthing. The frame
looks into a mailbox every quarter of an hour and takes the pictures and videos
from the senders you name. A mailbox made just for the frame works best, with
an address only the family knows. Fill it in on the settings page under
**Pictures sent by email**:

- **Mail server (IMAP):** `imap.gmail.com`, `outlook.office365.com`,
  `imap.mail.me.com` (iCloud), `imap.gmx.net`, `imap.web.de`
- **User name:** usually the whole address
- **Password:** Gmail, Outlook and iCloud want an *app password*, which you
  make in the account's security settings. The normal password is refused.
- **Who may send pictures:** `anna@example.com` for one person, `@family.de`
  for everybody at that domain, `*` for anybody. Empty takes nothing.

**Look now** on the same card tries the settings straight away and says what
it found; `picframe3 mail` does the same from a terminal. The pictures go into
`Mail` inside the picture folder, named after the day they were sent. The mail
stays in the mailbox unless you set **Afterwards** to delete it once its
pictures are on the frame. Mail from anybody else is never touched, and nor is
mail that your provider itself marked as forged.

**A USB stick** needs no network at all. Switch on **Play pictures from a
USB stick** under **Where the photographs come from** and restart the frame.
From then on, a stick plugged into the Pi is mounted at `/media/usb` by itself,
and a few seconds after its pictures have been read the frame shows only
those. Pull the stick out and the slideshow goes back to the usual folders;
plug the same stick in again and it carries on where it was. The stick has to
be formatted exFAT or FAT32 (most are). One stick at a time; a stick with no
pictures on it changes nothing. If you once added a line for `/media/usb` to
`/etc/fstab` by hand, take it out, because it gets in the way of the automatic
mount. `picframe3 doctor` says whether a stick is in.

Or, with none of these:

```bash
scp -r ~/Photos/Italy2025 pi@frame.local:~/Pictures/
```

Then:

```bash
picframe3 scan
```

A few thousand photographs take a minute or two the first time; after that
only new and changed files are read. You do not have to run this again — new
files are noticed within seconds — but it is the quickest way to get going.

### Finding pictures in the Library tab

**Folders.** The folder list offers every folder that holds pictures, and the
folders above them as well. With `South_Africa/South_Africa_2004/Cango_caves`,
choosing `South_Africa_2004` shows every picture of the trip, from all the
folders inside it, and the number beside it counts them all. The same goes for
the **Folder** list in the filter panel, which decides what the frame shows.
Choosing a folder shows that folder and the folders inside it, and nothing
else: `Trail` does not bring in a folder called `rail_trail` somewhere else.
In the **Show only the pictures in this folder** setting you can also type
part of a name. Text that is not the name of one of your folders is looked for
anywhere in the path, so `2004` there shows every folder with 2004 in its
name. Capital letters make no difference.

**Search.** The search box looks in the file's path and name, its title and
caption, its tags and its place name (and in the AI tags, if an assistant has
tagged your pictures and they are switched on). It works like this:

- Every word you type has to be found. `cango 2004` finds the pictures that
  have both.
- A word matches the start of a word, so `lis` finds *Lisbon*. You don't type
  a `*`; it is always there.
- Capital letters and accents make no difference: `chateau` finds *Château*.
- Punctuation separates words. `South_Africa_2004` is searched as the three
  words *South*, *Africa* and *2004* in that order, so it finds that folder.
- There is no `OR`, no `NOT` and no wildcard inside a word. Those are typed
  in as ordinary words.
- A search shows its best 120 matches. When there are more, add a word or
  choose a folder first.

With **Only the ones the frame is showing** ticked, the search looks for what
you typed as one piece of text anywhere in the name, title, caption, place
and tags of the pictures the frame is showing.

---

## Step 4 — Start it

```bash
sudo systemctl start picframe3@pi
```

The picture appears within a second or two, and from now on the frame starts
by itself on power.

```bash
systemctl status picframe3@pi          # is it happy?
journalctl -u picframe3@pi -f          # what is it doing?
```

Without SSH: **Settings → Logging → Show log** shows the latest lines in the
browser, with a button to copy them for a bug report. Passwords, mail addresses
and coordinates are taken out; file and folder names are not.

Open **`http://frame.local:9000/`** on your phone:

- **Now playing** — what is on screen and its metadata; previous / pause /
  next; brightness and interval
- **Library** — search, browse by folder, tap a thumbnail to jump to it
- **Settings** — everything worth changing live, applied immediately, with a
  button to write it to the config file

At the frame, a keyboard works (→ next, ← previous, `p` pause, `i` info,
`o` screen off, `c` clock) and a touchscreen understands swipes and taps. A
mouse works too once it is switched on under **Settings → Buttons**, where you
also choose what the left and the right button do. There is no pointer on the
screen, so it does not matter where the mouse is.

To let family and friends take a picture home, switch on **Settings →
Captions → QR code to save the picture while paused**. Pause the frame, scan
the code with the phone's camera, and press and hold the picture on the page
that opens. The phone has to be on the same network as the frame; a guest
Wi-Fi usually is not. The code also tells people the frame's address, and
without a password under **Web interface** they can open the settings there.
With a password, the settings stay shut, and saving the picture still works
without it: the link in the code opens only what is on the frame at that
moment, and it stops working an hour after the picture has gone.

To let them add pictures of their own, switch on **Settings → Guests → Let
guests add photos** and print the card with the code from the same page. A
guest scans it, chooses a photo, and sees it on the frame a moment later. They
can also pause the slideshow to look at it; that pause ends by itself after ten
minutes, and you can take the buttons away with **Guests may control the
slideshow**. Guests cannot look through your pictures there.

The page for guests, `http://frame.local:9000/add`, never asks for a password.
Without one under **Web interface**, though, a guest who shortens the address
gets to the settings. The code on the card holds the frame's address in
numbers: if your router gives the frame a new one, print the card again, or
have the router always give it the same.

---

## Coming from the Bookworm/Wayland picframe guide

If you already have a frame built the
[pi3d PictureFrame way](https://www.thedigitalpictureframe.com/), these are no
longer needed and can be removed:

| No longer needed | why |
|---|---|
| `labwc`, `wayfire` | there is no compositor; the frame is the only thing on the screen |
| `xwayland` | nothing X11 is involved |
| `libsdl2-dev` | SDL was pi3d's window layer |
| `wlr-randr` | screen power is DRM DPMS, handled internally |
| `~/.config/labwc/autostart`, `rc.xml` | nothing to autostart inside a session |
| `~/.config/systemd/user/picframe.service` | a system service starts at boot instead |
| console autologin (`raspi-config`) | no login is needed for the frame to appear |

Convert your settings first — it reports exactly what it carried over and what
it dropped:

```bash
picframe3 migrate ~/picframe_data/config/configuration.yaml
systemctl --user disable --now picframe        # the old one
picframe3 scan
sudo systemctl enable --now picframe3@pi
```

Note the **`--user`**: the pi3d picframe guide installs its service as a user
unit in `~/.config/systemd/user/picframe.service`. `sudo systemctl disable
picframe` therefore fails with "Unit picframe.service does not exist", which
reads like "it was already gone" — and it was not. The old frame then comes
back at the next login and the two fight over the screen.

Both cannot run at once: only one process can be DRM master.

---

## Making it look like a frame

Use the **Settings** tab, or edit `~/.config/picframe3/config.yaml` and
`sudo systemctl restart picframe3@pi`. A good starting point for a shelf:

```yaml
slideshow:
  interval: 120
  transition: random
  transition_time: 3
  kenburns: true
  portrait_pairs: true

viewer:
  fit: auto
  mat_style: single_bevel double_bevel float_shadow   # pick from these
  show_text: [title, date, location]
  text_seconds: 12

power:
  schedule:
    all: ["23:00-07:00"]      # screen off overnight
  dim_schedule:
    "20:00-23:00": 0.45       # dim in the evening
```

### Portrait orientation

Hang the monitor upright and tell the frame which way it is turned — in the
web interface under **Settings → Display → Rotate**, or in the config:

```yaml
display:
  rotate: 90      # monitor turned clockwise (its top edge now on the right)
                  # 270 for anticlockwise, 180 for upside down
```

Restart the frame. Photos, captions and the clock are then laid out upright
for the tall screen; if everything comes out upside down, use the other
quarter turn. No kernel setting is needed — the Pi's display hardware cannot
turn a picture by 90 degrees and most monitors offer no portrait mode, so the
frame does the turn itself. If you added a `video=…,rotate=90` line to
`/boot/firmware/cmdline.txt` for an earlier version, take it out again.

On a tall screen two portrait photos are not paired side by side, whatever
`slideshow.portrait_pairs` says.

### Two screens on one Pi

A Raspberry Pi 5 can drive a monitor on each of its two HDMI ports, each with
a slideshow of its own. Plug in both monitors, then switch it on in the web
interface under **Settings → Screen → Second screen with its own slideshow**,
or in the config:

```yaml
display:
  second_screen: true
```

Restart the frame. The second monitor then gets a frame of its own:

- **Its own settings page**, one port up from the first: normally
  `http://frame.local:9001/`. Each page shows which screen it belongs to
  and links to the other one.
- **Its own settings**, in `~/.config/picframe3/screen2.yaml`. The first
  time, they are a copy of the first screen's, so both start with the same
  pictures, timing and look. Change the picture folder on the second page to
  show other pictures there.
- **Its own index and trash**, in `~/.local/share/picframe3/screen2`. A
  picture removed on one screen goes to that screen's Removed tab.

Some things only one frame on the Pi should do, and they stay with the first
screen: Syncthing, pictures by mail, the network watchdog, the keyboard, touch
and GPIO buttons, the motion sensor and the daily update check. The second
page leaves them out. Home Assistant can see the second screen as a device of
its own once MQTT is switched on on its page.

The first screen is the monitor on HDMI 0 (`HDMI-A-1`, the port next to the
power socket), the second the one on HDMI 1. To swap them, set
`display.connector` to `HDMI-A-2` on the first page (**All settings →
Display**). Each screen keeps its port: if a
television is in standby when the frame starts, its screen waits for it
rather than taking the other monitor.

Both screens are one service. The Restart button restarts just the screen
whose page it is on. Updating from either page updates and restarts both,
and Shut down on either page switches the Pi off.

Videos on the second screen play without sound, because both screens would
use the same sound output.

Use a Pi 5 with 4 GB or more. Two slideshows on two 4K monitors were tested
on a Pi 5 with 8 GB: smooth, using little of the processor. Video on both
screens at the same time is more than a Pi should be asked for; showing
photographs only on the second screen (**Library → Include videos** off on
its page) keeps it easy.

### Home Assistant

Answer yes at step 5, or set `mqtt.enabled`, `mqtt.host` and credentials. The
frame appears as one device with a light (on/off and brightness), a pause
switch, next/previous/rescan/remove buttons, an interval number, transition and
order selectors, and sensors for the current picture and library size. No YAML
on the Home Assistant side.

### An AI assistant (Claude)

The frame can answer the Model Context Protocol, so an assistant such as
Claude can look at it and drive it: *what is on the frame right now?*, *show
only the pictures from Lisbon*, *make the pictures change every two minutes*.

1. In the frame's settings, open **AI assistants (MCP)** under *Rarely needed*
   and tick **Let an assistant connect**. It takes effect at once. The frame now
   answers at `http://<frame>:9000/mcp`.
2. On the computer the assistant runs on, copy `tools/mcp_bridge.py` from this
   repository somewhere permanent. It needs nothing but the `python3` the
   computer already has.
3. In the Claude desktop app, open **Settings → Developer → Edit Config** and add
   the frame to `claude_desktop_config.json`:

   ```json
   {
     "mcpServers": {
       "picframe3": {
         "command": "/usr/bin/python3",
         "args": ["/Users/you/picframe3/mcp_bridge.py",
                  "http://picture-frame.local:9000/mcp"]
       }
     }
   }
   ```

   Use the frame's own name or address. If you set a login
   (`http.auth_user`), put it in the address:
   `http://user:password@picture-frame.local:9000/mcp`.
4. Quit and reopen the Claude desktop app. The frame's tools appear under the
   name `picframe3`.

The assistant can look (status, the photograph, a screenshot, the library,
health, settings) and drive (next, pause, show a picture, screen on and off,
captions, filters, change a setting). It cannot change the web interface's own
settings, the MCP switches or any password. Removing the picture on screen,
restarting, shutting down and installing an update are only offered once you
also tick **Also allow remove, restart, shut down and update**; Remove then
still obeys *Remove pictures from the network*. Emptying the trash is never
offered.

The bridge only works while the computer it runs on is on the same network as
the frame. Do not forward port 9000 to the internet to get around that: the
web interface has no password by default, and neither does `/mcp`.

### Tagging pictures with Claude

With the assistant connected, ask it to **tag the new pictures on my frame**.
It looks at your pictures twenty at a time, on one numbered contact sheet, and
saves a few tags for each: *beach*, *snow*, *birthday*, *dog*, *mountains*.
Afterwards the tag filter on the Library tab, in Home Assistant and through the
assistant finds them, and so does the library search.

- **Any language.** Each tag is named in the languages under
  **Languages for AI tags** (empty: the caption language and English), and a
  filter finds it by any of them: *Strand*, *beach* and *plage* select the same
  pictures.
- **Only in the frame.** The tags are kept in the frame's index, never written
  into the photo files, so nothing travels back to the computer your pictures
  sync from. They belong to the picture's content, so a renamed or re-synced
  copy gets its tags back the next time tagging runs, without being looked at
  again.
- **Apart from your own.** Tags already in the files stay as they are. AI tags
  show as dashed chips marked ✦ under *On the wall*, with a × to take a wrong
  one off. **Filter and search by AI tags** switches them off without losing
  them; **Forget all AI tags** on the same settings page removes them.
- **A big library takes a few chats.** Every contact sheet stays in the
  conversation, so after about ten sheets Claude suggests carrying on in a new
  chat: say *continue tagging my frame* and it picks up where it stopped. After
  that it is only ever the new pictures.
- **People.** Claude does not recognise faces. Tell it who is in a picture
  (*the woman in cell 3 is Tanja*) and it adds that as a tag to that picture.

---

## Keeping it updated

Re-run the installer — it upgrades in place and leaves your configuration
alone:

```bash
curl -fsSL https://raw.githubusercontent.com/sapnho/Digital-Picture-Frame-Pi-2026/main/packaging/install.sh | bash
sudo systemctl restart picframe3@pi
```

**From the settings page (3.18.0 and later).** Once a day the frame compares
its version with the one on GitHub. When there is a newer one, a short note
appears at the foot of the Settings page, next to the version. That is all:
no notification, nothing on the frame's screen and nothing in Home Assistant.
*Look for an update* beside the version checks right away, and
`updates.check: false` stops the frame from contacting GitHub at all.

Next to the note is an **Update** button. It runs the same installer as the
command above, so you don't need SSH. Before it starts, it keeps a copy of the
version you have. It then waits for the new version to start and keep
running. If that doesn't happen, it puts the copy back and starts the old
version again. The note tells you how it went, and *What happened?* shows the
installer's output.

The button appears after you have updated once with the command above (to
3.19.0 or later), because that update installs what the button needs. It
does not need your password: the update runs as a small system service that
may do exactly this and nothing else, so it also works on frames set up
since April 2026, where `sudo` asks for a password. While it runs, the note
says which of its five steps it is on.

An update will not change the version of Pillow, FastAPI or numpy your frame
runs on across a major release: every dependency in `pyproject.toml` has an
upper bound, so patch and minor releases (where the security fixes are) arrive
by themselves, while a new major version waits for a release of picframe3 that
has been tested against it. A frame in a hallway should not be able to break
itself on a Tuesday evening.

To remove the service again (your pictures, config and index are kept):

```bash
picframe3 uninstall
```

That stops and removes the service, the `/usr/local/bin/picframe3` shim, the
udev rules, the polkit rules, the Samba share and the two units that switch
Syncthing on and off. Syncthing itself is left installed, along with its
folders and its pairings: it may well be keeping folders that have nothing to
do with the frame. Your configuration, index and
photographs are left exactly where they are; delete
`~/.local/share/picframe3/venv` if you also want the disk space back.

---

## Backing up the frame

SD cards do fail. Raspberry Pi OS and picframe3 are quickly installed again;
your pictures, your settings and the tags are not. So those are what the frame
keeps on a USB stick:

1. Plug a stick into the Pi. It has to be formatted exFAT or FAT32 (most are)
   and large enough for your pictures. What is on it already stays there.
2. Open **Settings → Backup** on the frame's page and click **Use this stick
   for backups**.

From then on the frame backs up once a day while the stick is in, and copies
only what is new. You can also keep the stick in a drawer and plug it in now
and then: the backup starts by itself after a few seconds. The page says when
the last one ran, and that something needs a look when the stick is full or
has not been seen for five weeks.

On the stick, the folder `picframe3-backup` holds the pictures as ordinary
files, which any computer can open, and one small zip per day with the settings
and what the frame has learned: the AI tags, the removed pictures and the play
history. The last seven are kept. **These zips contain the frame's passwords,
so keep the stick in a safe place.** A picture you remove on the frame stays on
the stick. Names that FAT and exFAT do not allow (`Dinner 12:30.jpg`) are
changed on the stick and put right by a restore. Picture folders on a network
drive are not part of the backup.

**On a new SD card**, write the card and plug the stick in *before* you run the
installer. Setup finds the backup and asks one question instead of all the
usual ones. It works with another user name too. Two things it cannot bring
back: a password on the file share, which it asks for again, and the Syncthing
pairing, because the new card has a new Syncthing id.

**On a frame that is already running**, **Settings → Backup** offers the days
on the stick. A restore replaces the settings and the tags, adds the pictures
that are missing, deletes none, and restarts the frame. The settings it
replaced stay beside the new ones as `config.yaml.before-restore`.

The frame can use one stick at a time. To play pictures from another stick,
take the backup stick out first.

### Without a stick, through Syncthing

For a frame whose USB ports are hard to reach. If Syncthing keeps your picture
folder in step in both directions, your pictures are on your computer already.
What is missing is one small file with the settings and tags, and the frame can
send that as well:

1. Under **Settings → Backup → Through Syncthing**, choose one of the paired
   computers and click **Send backups to it**. The choice is greyed out until
   Syncthing is set up on the frame and a computer is paired with it.
2. Open Syncthing on that computer. It says that the frame wants to share the
   folder **Picture Frame backup**. Click **Add**.
3. Under **General**, change the **Folder Path** to a **new, empty folder**, for
   example `~/Picture Frame Backup`. Syncthing creates it.
4. Under **Advanced**, set the **Folder Type** to **Receive Only**, so that the
   computer never sends anything back.
5. Click **Save**. After a minute the new folder has a `frame-….zip` and a
   `README.txt` in it.

> **Do not choose your Pictures folder itself**, or any other folder that has
> files in it. Syncthing would treat everything in there as part of the backup
> and go through all of it, which can take hours. A new folder inside Pictures
> is fine.
>
> Keep the new folder **out of the folder that you share with the frame**. The
> files would travel on to the frame and to every other device that gets your
> pictures, and **they contain the frame's passwords**.

One file a day arrives there, and the last seven are kept. It goes to that one
computer only.

**If you chose the wrong folder**, the Backup page says so and shows how to put
it right, and **Backup** in the list of settings gets a mark. The frame notices
when the folder on the computer was full already, and when the backup files turn
up among the shared pictures. It cannot see a full folder that is set to
**Receive Only**. That one costs a long scan, but nothing in it is at risk.

The path of an existing folder cannot be changed, so take the folder out and add
it again:

1. Open **Picture Frame backup** in Syncthing on the computer and note its
   **Folder ID** (`picframe3-backup-…`). Click **Edit**, then **Remove**. This
   deletes no files.
2. Click **Add Folder**. Enter the same Folder ID and the new path, tick the
   frame under **Sharing**, and set **Receive Only** under **Advanced**. The
   frame's offer does not come back by itself.
3. If the backup was among the shared pictures, delete the `frame-….zip` files
   that are left there.

Until that is done, do not click **Override Changes** in Syncthing on the frame.
It would delete everything in the wrongly chosen folder that is not on the
frame.

If Syncthing says that everything is up to date but no files are there, check
which path the folder has on the computer.

This is weaker than a stick. Syncthing keeps both sides the same, so a picture
deleted on the frame is deleted on the computer too. And pictures that Syncthing
does not carry are not backed up: with **Which way photographs travel** set to
receive only, that is everything that came by mail, from guests or from the
page. The Backup page names what is missing.

**On a new SD card**, install picframe3, pair it with the computer again, and
share both folders with it in Syncthing there. Wait until the pictures are back
on the frame. Then click **Settings → Backup → Restore from a file** and choose
the newest `frame-….zip`. The page says how many of its pictures are already on
the frame. The files in the `Settings` folder of a stick work here as well.

---

## Which Raspberry Pi

**Pi 4, 400 or 5.** picframe3 renders with OpenGL ES 3, which Mesa's `v3d`
driver provides on those boards.

The **Pi 2, 3 and Zero 2 W** have VideoCore IV, which stops at OpenGL ES 2.0.
They are not supported: `picframe3 setup` says so, `picframe3 doctor` fails the
OpenGL check, and starting the frame stops with a message naming the reason
rather than limping along at one frame a second.

**Video is where the two supported boards differ.** Photographs look the same
on either; video does not.

| | Pi 4 / 400 | Pi 5 |
|---|---|---|
| H.264 | hardware, up to 1080p60 | software (the CPU is fast enough) |
| HEVC / H.265 | hardware, up to 4Kp60 | hardware |
| In practice | **video up to 1080p** | **video up to 4K** |

There is no 4K H.264 decoder on a Pi 4 at all, so such a file is decoded on the
CPU and arrives at a few frames a second. And even where the decoder copes, a
4K frame is 33 MB of RGBA that the pipeline writes, the player copies and the
renderer uploads — around 4 GB/s at 30 fps, which is about all the memory
bandwidth a Pi 4 has, with the 4K scanout wanting its share on top. So 1080p is
the ceiling for video on a Pi 4 whatever the codec, and it is a comfortable
one: 1080p plays smoothly there, on a 4K panel too.

A **4K panel with 4K video** therefore means a Pi 5. Still photographs are
shown at full 4K on both boards.

`picframe3 doctor` says which board it is on and what that board will play, and
the log names any file that is too large for it.

---

## Troubleshooting

Run `picframe3 doctor` first — every line is a tick, or a cross with the exact
command that fixes it.

**Nothing on screen, the service keeps restarting**

```bash
journalctl -u picframe3@pi -n 50
```

*"could not become DRM master"* means something else owns the display: you are
on the desktop image, or an `ssh` session is running `picframe3 run` at the same
time as the service. Stop the other one. On a desktop image:
`sudo systemctl set-default multi-user.target && sudo reboot`.

**The frame drops off the network and does not come back** — on a 5 GHz network
the router sometimes has to leave its channel because it has heard radar (a
router's log says so: *"Radar wurde auf Kanal 52-64 erkannt"*, or in English a
DFS event). Some Raspberry Pi Wi-Fi drivers do not follow the change and stay
disconnected until the Pi is restarted. picframe3 handles this itself: a frame
that still sees its own network but has not been able to join it for an hour
(`network.reboot_if_seen_minutes`) restarts, and a router that is switched off
is never answered with a restart. Setup also turns Wi-Fi power saving off and
keeps the journal across restarts, so `journalctl -b -1 -u 'picframe3@*'` shows
what happened. If you would rather avoid the problem at the source, give the
router's 5 GHz band a fixed channel without radar detection (36 to 48); how to
do that differs by router, and it is optional.

**"permission denied" on /dev/dri/card0** — you have not rebooted (or logged
out and in) since the installer added the groups.

**Black screen, no errors** — the display is asleep. Check `power.schedule`,
and try `curl -XPOST localhost:9000/api/display_on`.

**Pictures look soft** — the source is smaller than the panel. picframe3
switches to a blur-fill rather than enlarging a small image more than 2.5×;
raise `viewer.upscale_limit` if you would rather it enlarged.

**iPhone photos are skipped** — install HEIC support:
`~/.local/share/picframe3/venv/bin/pip install pillow-heif`
(`picframe3 doctor` prints the same command with the path your frame is
actually running from.)

**The scan says files could not be read** — `picframe3 scan` lists each one
with the reason. Files that are damaged beyond use (an interrupted copy, bytes
that are no picture at all) can be moved out of the way with
`picframe3 scan --move-unreadable`. They go to the deleted folder and appear on
the Removed tab of the web page, where you can put one back or delete them for
good. HEIC pictures, files the frame may not read and other good files stay
where they are, and so does anything changed in the last ten minutes, which may
still be copying.

**Photographs have stopped arriving over Syncthing** — `picframe3 sync` says
where it stands: installed, running, which folder it keeps, who it is paired
with and whether anything is waiting to be accepted. `picframe3 sync on`
switches it back on, `picframe3 sync folder` re-creates the frame's folder if
it has gone missing.

**Videos do not play** — `picframe3 doctor` says whether GStreamer is visible.
The usual cause is a venv created without `--system-site-packages`.

**A video stutters** — check the board and the clip against the table under
[which Raspberry Pi](#which-raspberry-pi). On a Pi 4 anything above 1080p
stutters and no setting will fix it; the log says so by name when such a file
is indexed. Re-encoding those clips to 1080p, or moving the frame to a Pi 5,
are the two ways out.

**Console text over the picture** — add `consoleblank=0 logo.nologo
vt.global_cursor_default=0 quiet` to `/boot/firmware/cmdline.txt`. The
installer does this for you, keeping the previous file next to it as
`cmdline.txt.picframe3.bak`. It is a **single line** — that is how the
bootloader reads it — so the installer refuses to touch a `cmdline.txt` that
has somehow acquired more than one, and tells you instead.

**Keyboard or touchscreen does nothing** — `/dev/input/event*` is readable
only by root until `picframe3 setup` installs
`/etc/udev/rules.d/99-picframe3.rules`; being in the `input` group is not
enough on its own, because Raspberry Pi OS Lite runs no seat manager.
`picframe3 doctor` opens a device node and says so. Run `picframe3 setup`, then
reboot.

**Dates are in English although `viewer.locale` is set** — the language has
to be built on the Pi before the frame can use it, and only the language you
chose is built. The installer does that, and so does `picframe3 setup dates`;
after choosing a different one in the settings page instead, run
`picframe3 setup --yes` (it keeps your answers) and restart the frame. `picframe3 doctor` shows a sample date when it works. Only the dates
change: the system, the installer and the web interface stay in English.

**Place names never appear** — they need `geo.enabled` *and* `geo.contact`
(an email address, which OpenStreetMap's terms require). They fill in a few at
a time while the frame runs; `picframe3 scan` resolves the whole library at
once.
