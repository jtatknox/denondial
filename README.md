# Surface Dial → Denon AVR RS-232 Control

## Warranty Disclaimer

This software and associated instructions are provided “as is,” without warranty of any kind, express or implied, including but not limited to the warranties of merchantability, fitness for a particular purpose, and noninfringement.  
In no event shall the authors or contributors be liable for any claim, damages, or other liability, whether in an action of contract, tort, or otherwise, arising from, out of, or in connection with the software or the use or other dealings in the software.

By following these instructions, you acknowledge that you do so at your own risk. This includes—but is not limited to—potential issues with your Raspberry Pi hardware, Denon AVR, Surface Dial, home network, or connected devices.

## Introduction
This guide describes how to set up a Microsoft Surface Dial to control a Denon AVR via its RS-232 interface, using a Raspberry Pi Zero 2 W. The Pi listens to the Dial’s rotation and button presses, then sends corresponding commands to the AVR over a USB→RS-232 adapter.

## Hardware Needed
- Denon AVR with RS-232 control
- Raspberry Pi Zero 2 W with Raspberry Pi OS Lite
- Microsoft Surface Dial
- Micro USB male to USB C female adapter
- [USB Type C to DB-9 Adapter Cable](https://www.adafruit.com/product/5446)

## 1. Prepare Raspberry Pi OS

Boot and log into your Pi Zero 2 W.

```
wget https://github.com/conda-forge/miniforge/releases/latest/download/Miniforge3-Linux-aarch64.sh
bash Miniforge3-Linux-aarch64.sh
```

Install Mamba inside the base environment:

```
conda install mamba -c conda-forge
```

Create the `dial` environment. The service uses it.

```
mamba create -n dial python=3.11 pyserial evdev -c conda-forge
```

## 2. Pair the Surface Dial

Put the Dial in pairing mode (hold the button until LED flashes). On the Pi:

```
bluetoothctl
agent on
default-agent
scan on
pair XX:XX:XX:XX:XX:XX
trust XX:XX:XX:XX:XX:XX
connect XX:XX:XX:XX:XX:XX
quit
```

Replace XX:XX:XX:XX:XX:XX with your Dial’s MAC address.

## 3. Python Script

Save denon_dial.py to /home/pi/denon_dial.py

## 4. Test the Script

```
conda activate dial
python denon_dial.py
```

If it works, proceed to autostart.

## 5. Autostart on Boot

Edit /boot/firmware/cmdline.txt

```
sudo nano /boot/firmware/cmdline.txt
```
Delete the portion of the first line that says serial=

Create a systemd service:

```
sudo nano /etc/systemd/system/surface_dial.service
```

Contents:

```
[Unit]
Description=Surface Dial Denon Control
BindsTo=dev-ttyUSB0.device
After=dev-ttyUSB0.device

[Service]
User=pi
WorkingDirectory=/home/pi
Environment=PYTHONUNBUFFERED=1
ExecStart=/home/pi/miniforge3/envs/dial/bin/python /home/pi/denon_dial.py
Restart=always
RestartSec=1

[Install]
WantedBy=dev-ttyUSB0.device
```

Enable and start:

```
sudo systemctl daemon-reload
sudo systemctl enable surface_dial.service
sudo systemctl start surface_dial.service
```

## 6. Update an existing installation

Copy denon_dial.py to /home/pi/denon_dial.py

Copy surface_dial.service to /etc/systemd/system/surface_dial.service (this needs sudo).

Then run these commands in this order:

```
sudo systemctl daemon-reload
sudo systemctl reenable surface_dial.service
sudo systemctl restart surface_dial.service
```

`reenable` is necessary because `WantedBy` changed. It removes the old link.

## 7. Find the cause of a slow start

Do these steps immediately after a start of the Pi.

Find what delays the service:

```
systemd-analyze critical-chain surface_dial.service
```

Find the time of each event:

```
journalctl -b -o short-monotonic -u NetworkManager-wait-online -u bluetooth -u surface_dial
```

Make sure that Bluetooth has power:

```
bluetoothctl show | grep Powered
```

Stop the service, because it uses the serial port:

```
sudo systemctl stop surface_dial.service
```

Turn on the AVR. Ask it for its mute status:

```
/home/pi/miniforge3/envs/dial/bin/python -c "import serial; s=serial.Serial('/dev/ttyUSB0',9600,timeout=1); s.write(b'MU?\r'); print(s.read(64))"
```

- `b'MUON\r'` or `b'MUOFF\r'`: the Pi receives data from the AVR.
- `b''`: the Pi does not receive data. Examine the cable.

Start the service again:

```
sudo systemctl start surface_dial.service
```
