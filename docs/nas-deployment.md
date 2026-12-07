# NAS deployment: native Tuya P2 Mesh

Status: **deployed and validated on 2026-11-27** with Home Assistant 2026.11.2,
a TP-Link UB500 (RTL8761B) on `hci0`, and the production `hass` container on
host networking. The old MQTT bridge is stopped and kept as the rollback path.
The checklist below is retained for a fresh deployment. The production-specific
details and the local-Bluetooth root cause are recorded first.

## Validated production deployment (2026-11-27)

### Topology

- Home Assistant runs with `network_mode: host`, `CAP_NET_ADMIN`/`CAP_NET_RAW`,
  and `seccomp:unconfined`. Privileged mode and a `/dev/bus/usb` mount were not
  needed; keep the existing `/dev/ttyUSB0` device.
- A small DNS proxy container runs on the existing `hass` network at a free
  static address (for example `172.18.0.250`). Home Assistant uses that address
  as its DNS server so Docker service names (`whisper`, `wakeword`,
  `influxdb`, …) continue to resolve. The proxy forwards to Docker's embedded
  resolver at `127.0.0.11`.
- Home Assistant is reached directly at `http://<nas>:8123`. It leaves the
  `traefik` network, so the old debug router disappears; add a file-provider
  router if Traefik access is required.
- Host BlueZ is masked and a boot unit powers `hci0` and enables the MGMT
  advertising setting. The built-in Home Assistant Bluetooth entry for the
  local adapter is disabled (see below); ESPHome/Shelly proxy entries remain.

The DNS proxy and boot unit are in [`deploy/`](../deploy/):

```text
deploy/nas_dns_proxy.py       UDP/TCP DNS proxy to Docker's 127.0.0.11
deploy/tuya-p2-radio.service  btmgmt power on + advertising on at boot
```

### Compose fragment

```yaml
services:
  dnsproxy:
    image: homeassistant/home-assistant:stable
    restart: unless-stopped
    entrypoint: ["python3", "/dns_proxy.py"]
    volumes:
      - /path/to/deploy/nas_dns_proxy.py:/dns_proxy.py:ro
    networks:
      hass:
        ipv4_address: 172.18.0.250

  homeassistant:
    network_mode: host
    dns:
      - 172.18.0.250
    cap_add:
      - NET_ADMIN
      - NET_RAW
    security_opt:
      - seccomp:unconfined
    # Remove ports: and networks: from the old bridge-network service.
```

Install the boot unit, the settings watchdog, and the automatic radio recovery:

```bash
sudo cp deploy/tuya-p2-radio.service \
  deploy/tuya-p2-radio-watch.service \
  deploy/tuya-p2-radio-watch.timer \
  deploy/tuya-p2-radio-recover.service /etc/systemd/system/
sudo cp deploy/tuya-p2-radio-recover.py /usr/local/lib/
sudo chmod 755 /usr/local/lib/tuya-p2-radio-recover.py
sudo systemctl daemon-reload
sudo systemctl enable --now tuya-p2-radio.service
sudo systemctl enable --now tuya-p2-radio-watch.timer
sudo systemctl enable --now tuya-p2-radio-recover.service
```

The boot unit powers the adapter and enables LE. It does **not** enable
advertising: the integration owns advertising and enables it for each command
burst. The watchdog re-applies power and LE if the controller loses them, and
the recovery service rebinds the USB interface if the RTL8761B stops radiating.

### Root cause: local Bluetooth entry and the RTL8761B

With host networking, Home Assistant's USB/Bluetooth discovery auto-created a
`bluetooth` config entry for the local adapter (title like
`Unknown None (<adapter address>)`). The container has no D-Bus/BlueZ, so that
entry retried indefinitely and `habluetooth.scanner` competed with the raw-HCI
P2 radio. Symptoms were:

- `LE Set Extended Advertising Enable` failing with HCI `status 0x09` or
  `0x12`;
- `Bluetooth: hci0: Unexpected advertising set terminated event` in `dmesg`;
- light commands stopping although the radio had worked moments earlier.

Disable **only** that local adapter entry:

> Settings → Devices & services → Bluetooth → the adapter entry (the one named
> after the local adapter, **not** the ESPHome/Shelly proxies) → **Disable**.

The disabled state persists and prevents a duplicate USB discovery entry. Do
not mount `/run/dbus`; this integration needs raw HCI, not BlueZ.

The bulbs only accept **connectable legacy advertising** (`ADV_IND`). Do not
switch the integration to `ADV_NONCONN_IND`: the Tuya app and the working bridge
both use connectable PDUs, and the bulbs ignore non-connectable frames. Keep
the 26-byte P2 frame in the 31-byte legacy payload; extended advertising is not
used because the RTL8761B can exhaust its advertising sets.

If commands stop although HCI commands still succeed, the controller may have
stopped radiating. Check the kernel log:

```bash
sudo dmesg -T | grep -iE 'hci0|advertising' | tail
```

A fresh `Unexpected advertising set terminated event` means the adapter is
wedged. Rebind the USB interface:

```bash
sudo sh -c 'echo -n 1-3:1.0 > /sys/bus/usb/drivers/btusb/unbind'
sleep 2
sudo sh -c 'echo -n 1-3:1.0 > /sys/bus/usb/drivers/btusb/bind'
sleep 4
sudo systemctl restart tuya-p2-radio.service
```

Replace `1-3:1.0` with the interface from
`basename "$(readlink -f /sys/class/bluetooth/hci0/device)"`. Do **not** use
`btmgmt advertising on` as the recovery step: the integration owns advertising,
and mixing BlueZ's extended advertising with the integration's legacy PDUs can
recreate the fault. The `tuya-p2-radio-recover.service` unit performs this
rebind automatically when the kernel logs the event.

Then retry the light. Since 0.2.0 the light is always retryable and rapid
commands coalesce, so a transient error no longer permanently disables the
entity.

### Latency and colour

- Advertising duration defaults to `0.2` s and can be raised to `0.5` s or more
  on a marginal radio link. The controller's advertising interval is 20 ms; the
  burst is a reliability margin, not a hardware limit.
- Rapid brightness/slider updates are coalesced to the latest pending state
  instead of queueing every intermediate frame.
- Brightness-only changes include the current HS colour or colour temperature,
  so changing brightness no longer resets a coloured bulb to white/orange.

### Source and fallback

The native entry uses its own source ID with a sequence seed above any last
value used for that source; the bridge stayed on its own source. The bridge
remains installed but stopped. Do not control the same bulb from both
controllers at once. To roll back, stop/disable the native entry, start the
bridge, and restore the compose backup. See sections 6 and 8 for the reseeding
and rollback details.

The sequence counter is a **per-source replay counter**. If a source has already
been used with a bulb, every later command must stay above the last value the
bulb accepted. Lowering the counter makes the bulb silently discard every frame
even though the radio transmits normally. When in doubt, use a fresh source ID;
its counter namespace is empty and accepts the current value.

No keys, Bluetooth addresses, node IDs, or cloud credentials belong in this
file, the compose file, shell history, or logs. Values below are placeholders
such as `hciN`, `/path/to/config`, and `0x7D00`.

## 1. Hardware prerequisites

### Bluetooth adapter

- **Linux-friendly USB adapter** supported by the in-kernel `btusb` driver.
  Check `dmesg` after plugging it in.
- **Bluetooth LE 4.0 or newer**, with both LE scanning and legacy connectable
  LE advertising (peripheral role). Extended advertising is not used: the P2
  frame fits in the 31-byte legacy payload, and the RTL8761B can exhaust its
  extended advertising sets after repeated commands.
- Avoid BLE HID-only dongles, adapters that only support central/peripheral
  GATT, and adapters whose vendor driver has no mainline Linux support.
- A **USB extension cable or an adapter with an external antenna** is strongly
  recommended. The NAS enclosure, metal shelves, and USB 3.0 ports all reduce
  range. Keep the dongle away from USB 3.0 ports and from the NAS chassis.
- Use the dongle **dedicated to this integration**. Do not also configure it
  in Home Assistant's built-in Bluetooth integration, another HCI tool, or a
  second bridge. Raw HCI commands from competing users can interfere.
- Commonly available CSR8510 and RTL8761B-class dongles are examples of
  Linux-friendly BLE adapters, but verify the exact model against the NAS
  kernel and BlueZ version before buying.

### Placement and range

- The NAS must be within BLE range of every bulb. Indoors, expect roughly
  10–30 m through walls and floors, with large variation. The real range is
  unknown until the dongle is installed.
- Test from the intended location with the actual bulbs. If a bulb is at the
  edge of range, use the USB extension cable, move the dongle, or keep that
  bulb on the MQTT bridge fallback.
- Each adapter gets its own config entry. A second adapter for a distant area
  is not automatically meshed; it would need its own entry and radio, and is
  outside this checklist.

## 2. Host checks before changing compose

Run these on the NAS host, not inside the container:

```bash
lsusb
sudo dmesg | tail -n 50
bluetoothctl list
bluetoothctl show
```

Install the BlueZ tools if they are missing. Identify the adapter index
(`hci0`, `hci1`, …) and keep it powered. Host BlueZ usually powers the adapter
at boot; if it does not, bring it up explicitly:

```bash
sudo hciconfig hciN up
# or
sudo btmgmt -i N power on
```

The adapter must stay powered across reboots. If the NAS does not run BlueZ,
add a boot-time `hciconfig hciN up` unit or equivalent. The integration opens
raw HCI sockets but does not reset or power the controller itself.

Check that the adapter is not exclusively owned by another process and that
the Bluetooth kernel modules are loaded:

```bash
lsmod | grep -E 'bluetooth|btusb'
ls -l /sys/class/bluetooth
```

## 3. Compose changes for `hass-homeassistant-1`

Keep the existing service definition, image, config volume, timezone, and
restart policy. Add the Bluetooth-related settings below.

### 3.1 Initial lab recipe

The laptop lab used Podman with host networking, privileged mode, the USB bus,
`NET_ADMIN`/`NET_RAW`, and an unconfined seccomp profile. The production NAS
used the narrower 3.2 variant plus the DNS proxy; the privileged recipe below
is the initial lab fallback. The equivalent compose fragment is:

```yaml
services:
  homeassistant:
    container_name: hass-homeassistant-1
    image: homeassistant/home-assistant:stable
    restart: unless-stopped

    # Required by the validated recipe: the kernel exposed AF_BLUETOOTH only
    # in the host network namespace. Remove any `ports:` mapping when using
    # host networking; Home Assistant listens on 8123 on the host directly.
    network_mode: host

    # Validated first bring-up. This is broad: it grants all capabilities,
    # device access, and an unconfined seccomp profile. See 3.2 to reduce it.
    privileged: true
    security_opt:
      - seccomp:unconfined

    volumes:
      - /path/to/homeassistant/config:/config
      - /etc/localtime:/etc/localtime:ro
      - /dev/bus/usb:/dev/bus/usb

    environment:
      - TZ=${TZ:-UTC}
```

Notes:

- `network_mode: host` and `ports:` are incompatible. If the NAS HA instance
  currently publishes `8123:8123`, remove that mapping and update the reverse
  proxy or bookmarks to `http://<nas-address>:8123`.
- Mounting the whole `/dev/bus/usb` bus is convenient because USB bus/device
  numbers change after a reboot. It exposes all USB devices to the container;
  if that is not acceptable, pass only the dongle and add a matching device
  cgroup rule, accepting that the path may change on re-enumeration.
- If the NAS already runs Home Assistant with host networking or privileged
  mode, add only the settings it is missing.
- Do not add the docker socket or other unrelated privileges.

### 3.2 Least-privilege variant (validated production)

This is the validated production variant: host networking,
`NET_ADMIN`/`NET_RAW`, and `seccomp:unconfined`. The production NAS did not
need privileged mode or a `/dev/bus/usb` mount; the HCI interface is visible in
the host network namespace. Keep the existing `/dev/ttyUSB0` device for the
other integrations. The DNS proxy from the validated section is also required.
The USB lines below are only a fallback if the HCI interface is not visible:

```yaml
    privileged: false
    cap_add:
      - NET_ADMIN
      - NET_RAW
    security_opt:
      - seccomp:unconfined
    device_cgroup_rules:
      - "c 189:* rmw"        # USB character devices
    volumes:
      - /path/to/homeassistant/config:/config
      - /etc/localtime:/etc/localtime:ro
      - /dev/bus/usb:/dev/bus/usb
    # Alternative to the USB volume: pass one dongle path explicitly. The
    # bus/device numbers are not stable across reboots, so update this after
    # re-enumeration.
    # devices:
    #   - /dev/bus/usb/BUS/DEVICE:/dev/bus/usb/BUS/DEVICE
```

`CAP_NET_RAW` is the hard requirement for raw HCI. `NET_ADMIN` is kept because
the validated recipe included it. The USB device and cgroup rule let the
container see the dongle; in many kernels the HCI interface itself is already
provided by the host, so the USB mount may turn out to be unnecessary once
tested. Do not remove it until raw HCI has been verified after a reboot.

Apply and validate:

```bash
docker compose config
docker compose up -d homeassistant
docker compose ps
docker inspect hass-homeassistant-1 --format '{{.HostConfig.NetworkMode}} {{.HostConfig.Privileged}}'
```

The service name is whatever your compose file uses; the example calls it
`homeassistant`. Confirm the Home Assistant UI is reachable on port 8123 after
switching to host networking.

## 4. Verify raw HCI inside the container

The whole point of the compose changes is to make this work **inside** the
Home Assistant container. Check the adapter list first:

```bash
docker exec hass-homeassistant-1 sh -c 'ls -l /sys/class/bluetooth'
```

Expected: one or more `hciN` entries. Then open a raw HCI socket:

```bash
docker exec hass-homeassistant-1 python3 -c \
  "import socket; s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI); print('HCI OK'); s.close()"
```

If this fails:

| Error | Meaning | Fix |
| --- | --- | --- |
| `Address family not supported by protocol` (`EAFNOSUPPORT`) | The container's network namespace does not expose the Bluetooth socket family | Use `network_mode: host`, as in the validated lab recipe. Privileged mode alone is not enough on such kernels. |
| `Permission denied` (`EACCES`/`EPERM`) | Missing `CAP_NET_RAW`; if a device node is opened directly, the device cgroup may also block it | Add the capability and device rule, or use the validated privileged recipe while debugging. |
| No `hciN` entries | Dongle not enumerated on the host, driver/firmware missing, or sysfs not visible in the container | Check `lsusb` and `dmesg` on the host, then `ls -l /sys/class/bluetooth` inside the container. |
| Adapter appears but commands time out | Adapter is down, held by another process, or the dongle lacks advertising support | Power it on the host, stop competing Bluetooth users, and test with a known-good dongle. |

Once the integration is deployed (section 5), repeat the check through its
radio module to confirm HCI bind and advertising setup, not just socket
creation.

## 5. Deploy the integration

The integration is installed into the Home Assistant configuration directory,
which is the host path mounted at `/config`.

### HACS

1. In Home Assistant, open HACS → **Custom repositories**.
2. Add `https://github.com/rplevka/tuya-ble-mesh` as an **Integration**.
3. Install **Tuya P2 Mesh**.
4. Restart Home Assistant.

### Manual copy

```bash
# On the NAS host, with the HA config path mounted at /path/to/config:
rsync -a --delete custom_components/tuya_p2_mesh/ \
  /path/to/homeassistant/config/custom_components/tuya_p2_mesh/
```

Then restart Home Assistant:

```bash
docker restart hass-homeassistant-1
```

Confirm the deployed `custom_components/tuya_p2_mesh` directory is present and
that the old `tuya_ble_mesh` probe is not being installed. Other unrelated
custom integrations are fine; the key point is that HACS sees only
`tuya_p2_mesh` as this repository's integration. Do not copy
`tools/diagnostics/tuya_ble_mesh/` (the old cloud probe), and do not copy any
obsolete working trees.

After restart, check **Settings → System → Logs** for a loader warning only.
There should be no `tuya_p2_mesh` setup error.

Then run the integration's direct radio check inside the container, replacing
`hciN` with the dongle's adapter name:

```bash
docker exec -w /config/custom_components/tuya_p2_mesh hass-homeassistant-1 \
  python3 -c "from radio import P2Radio; r = P2Radio('hciN'); r.detect_mode(); print('HCI bind OK, extended mode:', r.extended); r.stop_advertising(); print('advertising stop OK'); r.close()"
```

Expected output is similar to:

```text
HCI bind OK, extended mode: False
advertising stop OK
```

## 6. Add the integration and bulbs

1. **Settings → Devices & services → Add integration → Tuya P2 Mesh**.
2. Select the dongle adapter (`hciN`), source ID, sequence seed, and
   advertising duration (default `0.2` s, minimum `0.2` s). Use a source ID
   that is separate from the bridge and from any test scripts.
   - Choose a sequence seed **above any last value used for that source ID**:
     the bridge's last value if you reuse its source, or the previous test/lab
     counter for a fresh source. The counter must keep increasing; never lower
     it. The seed only initialises the counter when
     `.storage/tuya_p2_mesh_sequence.json` is absent. Restarting, reloading,
     reconfiguring, or recreating the entry does not reset an existing counter.
     To change it, follow
     [Reseeding or recovering the sequence counter](#reseeding-or-recovering-the-sequence-counter).
   - Use the same source ID consistently across restarts; changing it changes
     the bulb's replay-counter namespace. The counter file is not reset when the
     source changes. A higher value is fine for a fresh source, but never lower
     it for a source the bulbs have already seen.
   - The advertising duration is the initial value; it can be changed later
     with **Reconfigure** without recreating the entry. `0.2` s was validated
     for responsive control; rapid updates coalesce to the latest state.
3. The scan waits ten seconds. P2 bulbs do not advertise while idle, so
   discovery often returns nothing; leave the selection empty and enter the
   bulb's Bluetooth address manually.
4. Enter the node ID (hex), local key, friendly name, and beacon key if you
   have it. If not, use the beacon-key capture step: toggle the bulb OFF and ON
   in the Tuya app within the 30-second window, or paste the key manually.
5. Confirm the ON/OFF test visibly changed the bulb. Only then finish the
   flow.
6. Add further bulbs with the integration's **Configure** options flow. The
   adapter and beacon key are reused; each bulb needs its own address, node ID,
   and local key.
7. For grouping, create a Home Assistant light group helper over the new light
   entities (Settings → Devices & services → Helpers → Group → Light). Native
   P2 group addresses are not implemented; the helper sends one advertisement
   per member.

### Reseeding or recovering the sequence counter

The counter is shared by every integration operation and is stored in
`.storage/tuya_p2_mesh_sequence.json`. A normal restart, reload, reconfigure, or
entry recreation leaves it untouched. The configured seed is applied again only
when that file is absent.

If commands stop after a source change or a manual reseed, do not keep lowering
the counter. The bulb may already have accepted a higher value for that source
and now discards every lower frame as a replay. Use a fresh source ID, or set
the counter above the highest value ever transmitted for the existing source.
The radio still reports successful HCI commands in this situation, so the Home
Assistant log is not a reliable indicator.

To reseed deliberately (for example when moving from the bridge), or to recover
from a corrupt file:

1. Back up the Home Assistant configuration (including `.storage/`) and record
   the highest sequence value ever used for this source ID.
2. In Home Assistant, remove the Tuya P2 Mesh config entry. Skip this step only
   when recovering a corrupt file and reusing the entry's stored seed.
3. Stop Home Assistant.
4. Back up, then remove or rename `.storage/tuya_p2_mesh_sequence.json`.
5. Start Home Assistant. If you kept the entry, setup recreates the file from
   the entry's stored seed; otherwise add the entry again with the desired
   sequence seed.
6. Confirm the counter is above the highest value ever used for the same source
   ID. If unsure, use a fresh source ID instead. Never lower it below a value
   the bulbs may have accepted, and never run the bridge and the native
   integration concurrently.

A corrupt file fails setup with a `SequenceError`, which Home Assistant surfaces
as `ConfigEntryNotReady`. The error message repeats the
stop/back-up/remove/start procedure. Do not edit or delete the counter file
while Home Assistant is running.

Keys are stored in the Home Assistant config entry. Do not put them in YAML,
compose environment variables, or this document. The old bridge configuration
and the Tuya app/cloud are the one-time source of those values.

## 7. Acceptance test before cutover

Run these from Home Assistant, not from a shell, and have the user visually
confirm each bulb:

- [ ] Office bulb on, off, 30/50/100% brightness.
- [ ] Red and blue colour at 50% brightness.
- [ ] Select a colour, then change only brightness; the colour is retained.
- [ ] Warm 2000 K and cool 6500 K at 50% brightness.
- [ ] Kids room bulb on and off.
- [ ] Rapid slider/click updates settle on the latest state without a long queue.
- [ ] Light-group on at 50% and off.
- [ ] The local adapter's built-in `bluetooth` config entry is disabled; no
      `habluetooth` errors after a restart.
- [ ] Voice/Wyoming, InfluxDB, and MQTT entries are loaded after the host-net
      cutover.
- [ ] Restart Home Assistant; the persisted sequence counter is not reset and
      commands still work.
- [ ] No `tuya_p2_mesh` errors in the log.
- [ ] A command still works after a NAS reboot; the boot radio unit leaves
      `hci0` powered and LE enabled, and the integration enables advertising
      for the first command.
- [ ] Both the settings watchdog and the recovery service are active:
      `systemctl is-active tuya-p2-radio-watch.timer tuya-p2-radio-recover.service`.
- [ ] After a simulated `Unexpected advertising set terminated event`, the
      recovery service rebinds the adapter and the next light command works
      without restarting Home Assistant.

The laptop lab record has the validated commands, observed timings, and the
sequence-persistence check: [test-lab.md](test-lab.md). Do not declare the NAS
deployment successful from API responses alone; P2 transmission is
fire-and-forget and the visible bulb response is the acceptance test.

## 8. Cutover and fallback to the MQTT bridge

The existing MQTT bridge (`tuya-p2-bridge.service` on its own host) remains
the fallback throughout.

1. Before cutover, back up the compose file and Home Assistant configuration
   (including `.storage/`), and record the bridge's last sequence value.
2. Keep the bridge installed and its config intact. Do not uninstall the
   bridge service during the trial.
3. After the native integration passes the acceptance test, stop the bridge
   service (or disable its MQTT entities) before the native entry starts
   controlling the bulbs. Use a native source ID separate from the bridge, but
   do not control the same bulb from both controllers at once; separate sources
   avoid sequence collisions, not racing commands or flicker.
4. Keep the bridge installed and its configuration intact for a rollback
   window, but leave it stopped while the native path is active. Remove the
   bridge only after the user is satisfied.

Rollback:

```bash
# On the bridge host:
sudo systemctl start tuya-p2-bridge.service
systemctl is-active tuya-p2-bridge.service
```

Then disable the Tuya P2 Mesh config entry in Home Assistant (or remove the
integration) so the native radio stops advertising before the bridge starts,
and re-enable the MQTT entities. Do not run both controllers concurrently. Do
not delete the bridge config, the integration's
`.storage/tuya_p2_mesh_sequence.json`, or the Home Assistant backup until the
rollback window closes. If the native path is used again later, its counter must
still be above the last value the bridge has sent for the same source ID; reseed
it with the procedure in section 6 if necessary.

## 9. Blocking the Tuya cloud

The native integration does not contact the Tuya cloud at runtime. Once the
bulbs are commissioned, you can block Tuya cloud endpoints at the gateway or
router if you want to enforce that boundary.

- Runtime control, discovery, and key use are entirely local. Blocking the
  cloud does not break existing bulbs.
- **New bulb pairing needs the app/cloud once** (pairing into the mesh,
  obtaining the local key, and, on first setup, the home beacon key).
  Temporarily allow the cloud, or pair from a phone on mobile data, then
  restore the block.
- The Tuya app's cloud control of these bulbs will stop working while the
  cloud is blocked; local Home Assistant control continues to work.
- If Home Assistant also runs the built-in Tuya cloud integration, blocking
  the cloud will break that integration. Remove or disable it first if it is
  no longer used.
- Do not block GitHub/HACS, your MQTT broker, or Home Assistant's own update
  and remote-access traffic while blocking Tuya.
- Blocking is a network policy, not an integration feature. Record the exact
  domains/rules in your router configuration, not in this repository.

## 10. Security notes

- The validated production recipe uses host networking, `CAP_NET_ADMIN`/
  `CAP_NET_RAW`, and `seccomp:unconfined`, not privileged mode. The
  `/dev/bus/usb` mount is optional and was not needed in the validated setup;
  if used, it exposes every USB device on the NAS to the container.
- Install the integration from the trusted repository only, and review the
  code before granting `CAP_NET_RAW`.
- Integration diagnostics redact all keys, but still include the adapter name,
  bulb addresses, and node IDs. Review before attaching to an issue.
- The old diagnostic probe under `tools/diagnostics/tuya_ble_mesh/` is not
  installed by HACS and is not part of this deployment. Keep it admin-only if
  it is ever used; its API response can expose secret keys.

## 11. Rollback of the compose changes

If the native deployment is abandoned, restore the previous compose file and
recreate the container:

```bash
docker compose up -d homeassistant
```

Restore the previous compose file from the backup, removing host networking,
the capability grants, the DNS proxy service, and the seccomp override.
Disable `tuya-p2-radio.service` and restore the previous `ports:`/network
mappings and reverse-proxy configuration. Then restart the MQTT bridge as
described in section 8.
