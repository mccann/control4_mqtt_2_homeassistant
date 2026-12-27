# MQTT Media Player Custom Component for Home Assistant

> **Experimental:** media room support is experimental. It works in basic use, but playback state tracking in particular is not fully reliable. Expect rough edges, and treat this component as unsupported compared with the rest of the bridge.

This custom component adds MQTT auto-discovery support for media_player entities in Home Assistant, enabling seamless integration with the Control4 to Home Assistant MQTT Bridge.

## Why This Component?

Home Assistant's built-in MQTT integration supports auto-discovery for many platforms (lights, switches, sensors, etc.) but **does not support media_player entities**. This custom component fills that gap by:

- Adding `mqtt_media_player` platform with full auto-discovery support
- Following Home Assistant's standard MQTT discovery patterns
- Enabling Control4 media rooms to appear automatically in Home Assistant
- Supporting source selection, volume control, mute, power, and state tracking

## Installation

### Method 1: Manual Installation

1. Copy the `mqtt_media_player` folder to your Home Assistant `custom_components` directory:
   ```
   <config_dir>/custom_components/mqtt_media_player/
   ```

2. Your directory structure should look like:
   ```
   config/
   ├── custom_components/
   │   └── mqtt_media_player/
   │       ├── __init__.py
   │       ├── config_flow.py
   │       ├── const.py
   │       ├── diagnostics.py
   │       ├── manifest.json
   │       ├── media_player.py
   │       └── translations/
   │           └── en.json
   └── configuration.yaml
   ```

3. Restart Home Assistant

4. Add the integration (see Configuration below)

### Method 2: Using HACS (Future)

This component could be added to HACS for easier installation and updates.

## Configuration

In Home Assistant, go to Settings → Devices & Services → Add Integration and choose **MQTT Media Player**. There is nothing to fill in. The MQTT integration must be set up first.

Entities are then created through MQTT auto-discovery, each with its own device. They are listed under the MQTT Media Player integration, not under MQTT.

**Upgrading from a setup in `configuration.yaml`** (a `mqtt_media_player:` line)**:** replace the files and restart Home Assistant: the integration is added for you and existing entities are kept. You can then remove the line.

Once installed:
1. Install and configure the Control4 to Home Assistant MQTT Bridge driver
2. Add a room ID to the "Media Room IDs" property in the driver
3. Run "Publish Auto-Discovery" action in Control4
4. The media player entity will automatically appear in Home Assistant

## MQTT Topics

The driver publishes to these topics:

### Discovery
- `homeassistant/media_player/control4_room_{id}/config` - Auto-discovery configuration

### State
- `homeassistant/media_player/control4_room_{id}/state` - Media player state (JSON)
- `homeassistant/media_player/control4_room_{id}/availability` - Publishes `online`. The driver never publishes `offline`, so entities don't become unavailable if the bridge goes down

### Commands
- `homeassistant/media_player/control4_room_{id}/set` - Control commands

## State Format

The state topic publishes JSON with the following fields:

```json
{
  "state": "off|on|idle|playing|paused",
  "volume_level": 0.5,
  "is_volume_muted": false,
  "device_class": "tv",
  "source": "Apple TV",
  "source_mode": "listen",
  "sources": [{"id": 123, "name": "Apple TV"}, {"id": 456, "name": "Radio"}],
  "media_title": "Song title",
  "media_artist": "Artist",
  "media_album": "Album",
  "media_channel": null,
  "media_image_url": "https://example.com/artwork.jpg",
  "media_context": "Playlist name",
  "media_context_type": "playlist",
  "app_name": null
}
```

- `state`: Current state, depending on the driver's **Media Room Button-Press Tracking** property:
  - Enabled (the default): `playing`, `paused` or `idle`, from the room's play, pause and stop events, or `off`
  - Disabled: designed to work like Home Assistant's official Control4 integration. `playing` and `paused` are read from the source, `on` means that it is stopped or doesn't report its state, and `off` that the room is off
  - A `sync_state` command can set the state (`playing`, `paused` or `idle`) in either case, unless the source reports its own
- `volume_level`: Volume level from 0.0 to 1.0
- `is_volume_muted`: Boolean mute state
- `device_class`: `tv` if the room has Watch sources, `speaker` if it only has Listen sources, or `null` if it has none
- `source`: Name of the source in use, or `null`. When Control4's Digital Media is playing, this is the service it plays from, such as TuneIn
- `source_mode`: `watch` if the source was selected to watch, `listen` if it was selected to listen to, or `null` if there is no source or it isn't known. This tells apart, for example, watching an Apple TV and using it for AirPlay audio. Home Assistant shows it as an attribute, for use in automations and templates: `{{ state_attr('media_player.den_media', 'source_mode') }}`
- `sources`: What can be selected: the sources in the room's Watch and Listen menus. Sources that share a name have their ID added to it
- `media_title`, `media_artist`, `media_album`, `media_channel`, `media_image_url`: What is playing, from the room's `CURRENT MEDIA INFO` variable. Each is `null` if the source doesn't report it
- `media_context`, `media_context_type`: What the track is played from, and its type, such as `playlist`, `album`, `artist`, `show`, `station` or `collection` (Liked Songs). Home Assistant shows both as attributes, and a playlist also as `media_playlist`. Only Spotify is known to report it, otherwise they are `null`
- `app_name`: The app or service that the source is playing, if it names one in an `APP_NAME` or `CURRENT_SERVICE` variable, otherwise `null`. For example, a Sonos playing Spotify has `Sonos` as its `source` and `Spotify` here

## Command Format

Commands are sent to the command topic in two formats:

### Simple String Commands
- `ON` - Turn on the media room. Control4 has no command for this, so the driver selects the source used last, or the first one if it hasn't seen the room in use
- `OFF` - Turn off the media room (ROOM_OFF command)
- `0.0` to `1.0` - Set volume level (0% to 100%)
- `true` - Mute audio
- `false` - Unmute audio

### JSON Commands
```json
{"command": "select_source", "source_id": 123} // Select a source, by its ID in "sources"
{"command": "volume_up"}         // Volume up by one Control4 step
{"command": "volume_down"}       // Volume down by one Control4 step
{"command": "media_play"}        // Play
{"command": "media_pause"}       // Pause
{"command": "media_stop"}        // Stop
{"command": "media_next_track"}  // Skip forward
{"command": "media_previous_track"} // Skip backward
{"command": "scan_forward"}      // Fast forward / Scan forward
{"command": "scan_reverse"}      // Rewind / Scan reverse
```

## Supported Features

- Turn On/Off
- Source Selection
- TV or Speaker Type, from the room's Watch and Listen menus
- Volume Control (0-100%), and volume up/down in Control4's own steps
- Mute/Unmute
- State Tracking (off/on/idle/playing/paused)
- Transport Controls (Play/Pause/Stop)
- Next/Previous Track (Skip)
- Scan Forward/Reverse (Fast Forward/Rewind)

## Troubleshooting

### Entity Not Appearing

1. **Verify custom component is installed**
   - Check `config/custom_components/mqtt_media_player/` exists
   - Check MQTT Media Player is listed in Settings → Devices & Services
   - Check Home Assistant logs for component loading errors

2. **Check MQTT topics**
   - Use MQTT Explorer to verify topics are being published
   - Verify discovery topic exists: `homeassistant/media_player/control4_room_{id}/config`

3. **Verify MQTT discovery is enabled**
   - In Home Assistant, go to Settings → Devices & Services → MQTT
   - Ensure "Enable discovery" is checked (usually enabled by default)

4. **Check Home Assistant logs**
   - Look for errors related to `mqtt_media_player`
   - Enable debug logging for more details:
     ```yaml
     logger:
       logs:
         custom_components.mqtt_media_player: debug
     ```

5. **Download diagnostics**
   - On the device's page, **Download diagnostics** gives the discovery message, topics and current state

6. **Restart Home Assistant**
   - After installing the component
   - After publishing discovery messages

### Commands Not Working

1. **Check command topic subscription** in Home Assistant logs
2. **Verify Control4 driver** is receiving MQTT messages (check driver logs)
3. **Test with MQTT Explorer** by manually publishing to command topics

## Development

### Testing Discovery Messages

You can manually publish discovery messages using MQTT Explorer or mosquitto_pub:

```bash
mosquitto_pub -h YOUR_BROKER_IP -t "homeassistant/media_player/test/config" -m '{
  "name": "Test Media Player",
  "unique_id": "test_player",
  "state_topic": "homeassistant/media_player/test/state",
  "command_topic": "homeassistant/media_player/test/set",
  "platform": "mqtt_media_player"
}'
```

Then publish a state:

```bash
mosquitto_pub -h YOUR_BROKER_IP -t "homeassistant/media_player/test/state" -m '{
  "state": "idle",
  "volume_level": 0.5,
  "is_volume_muted": false
}'
```

## Credits

Created to enable full Control4 to Home Assistant integration via MQTT with auto-discovery support.

## License

MIT License. See the `LICENSE` file in the root of this repository.
