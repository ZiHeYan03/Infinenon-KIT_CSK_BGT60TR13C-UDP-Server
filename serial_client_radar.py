    #!/usr/bin/env python3
"""
Serial client for XENSIV 60GHz Radar RD map streaming.

Binary frame protocol (little-endian):
  [8B sync] [4B frame_num] [4B payload_size] [4096B rd_map float16] [4B crc32]
  Total: 8 + 4 + 4 + 4096 + 4 = 4116 bytes per frame

Requires: pyqtgraph, PyQt6 (or PyQt5), numpy, pyserial
  pip install pyqtgraph PyQt6 numpy pyserial
"""
import serial
import optparse
import time
import struct
import numpy as np
import threading
import queue
import binascii
import sys

# ---------------------------------------------------------------------------
# Radar and Pipeline Constants  (must match udp_client_radar.py exactly)
# ---------------------------------------------------------------------------
NUM_SAMPLES_PER_CHIRP = 128
NUM_CHIRPS_PER_FRAME = 32
C = 3e8
LOWER_FREQ = 60999999000
UPPER_FREQ = 62000001000
BANDWIDTH = UPPER_FREQ - LOWER_FREQ
CENTER_FREQ = (LOWER_FREQ + UPPER_FREQ) / 2
WAVELENGTH = C / CENTER_FREQ
CHIRP_REP_TIME = 0.000279875

RANGE_RES = C / (2 * BANDWIDTH)
VELOCITY_RES = WAVELENGTH / (2 * NUM_CHIRPS_PER_FRAME * CHIRP_REP_TIME)

DEFAULT_BAUD = 2000000

# ---------------------------------------------------------------------------
# Binary protocol constants  (must match serial_task.h)
# ---------------------------------------------------------------------------
# 8-byte sync: 0x7F 'R' 'D' 'M' 'A' 'P' 0x7F 0x00
SYNC_MARKER = b'\x7F\x52\x44\x4D\x41\x50\x7F\x00'
SYNC_LEN    = len(SYNC_MARKER)       # 8
HEADER_SIZE = 4 + 4                   # frame_num(4) + payload_size(4)
RD_ROWS = NUM_SAMPLES_PER_CHIRP // 2  # 64
RD_COLS = NUM_CHIRPS_PER_FRAME        # 32
RD_PAYLOAD_SIZE = RD_ROWS * RD_COLS * 2  # 4096 (float16)
CRC_SIZE = 4
FRAME_TOTAL = SYNC_LEN + HEADER_SIZE + RD_PAYLOAD_SIZE + CRC_SIZE  # 8212

# ---------------------------------------------------------------------------
# CRC-32 (same polynomial as the embedded side: 0xEDB88320 reflected)
# ---------------------------------------------------------------------------
def crc32(data: bytes) -> int:
    return binascii.crc32(data) & 0xFFFFFFFF

# ---------------------------------------------------------------------------
# Serial receiver thread
# ---------------------------------------------------------------------------
def receive_serial_data_task(ser, data_queue):
    print("Started receiving from serial port (binary mode)...")
    print(f"Frame layout: {SYNC_LEN}B sync + {HEADER_SIZE}B hdr + "
          f"{RD_PAYLOAD_SIZE}B payload + {CRC_SIZE}B crc = {FRAME_TOTAL}B total")

    buf = bytearray()
    good_frames = 0
    bad_frames  = 0

    with open("serial_radar_data.bin", "wb") as f:
        while True:
            try:
                incoming = ser.read(ser.in_waiting or 1)
                if not incoming:
                    continue
                buf.extend(incoming)

                while True:
                    # ---- locate sync marker ----
                    sync_pos = buf.find(SYNC_MARKER)
                    if sync_pos == -1:
                        # keep last (SYNC_LEN-1) bytes in case a partial sync
                        if len(buf) > SYNC_LEN - 1:
                            text_part = bytes(buf[:-(SYNC_LEN - 1)])
                            try:
                                text = text_part.decode('ascii', errors='ignore').strip()
                                if text and all(c.isprintable() or c in '\r\n' for c in text):
                                    print(f"[Device] {text}")
                            except:
                                pass
                            buf = buf[-(SYNC_LEN - 1):]
                        break

                    # print any device text that appeared before the sync
                    if sync_pos > 0:
                        text_part = bytes(buf[:sync_pos])
                        try:
                            text = text_part.decode('ascii', errors='ignore').strip()
                            if text and all(c.isprintable() or c in '\r\n' for c in text):
                                print(f"[Device] {text}")
                        except:
                            pass
                        buf = buf[sync_pos:]

                    # ---- wait for complete frame ----
                    if len(buf) < FRAME_TOTAL:
                        break

                    # ---- parse header ----
                    off = SYNC_LEN
                    frame_num, payload_size = struct.unpack_from('<II', buf, off)
                    off += 8  # past frame_num + payload_size

                    # sanity-check payload_size
                    if payload_size != RD_PAYLOAD_SIZE:
                        # false sync - skip this byte and re-search
                        buf = buf[1:]
                        bad_frames += 1
                        continue

                    # ---- extract payload + crc ----
                    payload_bytes = bytes(buf[off : off + payload_size])
                    off += payload_size
                    crc_recv = struct.unpack_from('<I', buf, off)[0]

                    # ---- validate CRC ----
                    crc_calc = crc32(payload_bytes)
                    if crc_calc != crc_recv:
                        # corrupted frame - skip this sync and re-search
                        buf = buf[1:]
                        bad_frames += 1
                        continue

                    # ---- frame is valid ----
                    rd_map = np.frombuffer(payload_bytes, dtype=np.float16).astype(np.float32).copy().reshape((RD_ROWS, RD_COLS))

                    # save raw frame to disk
                    f.write(bytes(buf[:FRAME_TOTAL]))
                    f.flush()

                    # push to plot queue (drop oldest if full)
                    if data_queue.full():
                        try:
                            data_queue.get_nowait()
                        except queue.Empty:
                            pass
                    data_queue.put((frame_num, rd_map))

                    good_frames += 1
                    print(f"Frame {frame_num} OK  ({RD_ROWS}x{RD_COLS})  "
                          f"[good={good_frames} bad={bad_frames}]")

                    # consume this frame from the buffer
                    buf = buf[FRAME_TOTAL:]

            except Exception as e:
                print(f"Serial receiver error: {e}")
                import traceback; traceback.print_exc()
                break

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def serial_client_radar(port, baudrate, render_plot_enabled):
    print("=" * 80)
    print("Serial Client for Radar data")
    print("=" * 80)
    print(f"Connecting to Serial Port: {port} at {baudrate} baud")

    try:
        ser = serial.Serial(port, baudrate, timeout=1)
    except Exception as e:
        print(f"Error opening serial port {port}: {e}")
        return

    time.sleep(0.5)
    ser.reset_input_buffer()

    print("Sending START command to enable radar streaming...")
    ser.write(b'START\n')
    ser.flush()
    time.sleep(0.2)

    data_queue = queue.Queue(maxsize=10)
    serial_thread = threading.Thread(
        target=receive_serial_data_task, args=(ser, data_queue), daemon=True)
    serial_thread.start()

    # ---- GUI ----
    if render_plot_enabled:
        # pyqtgraph: GPU-accelerated, easily sustains 60+ fps for heatmaps
        import pyqtgraph as pg
        from pyqtgraph.Qt import QtCore, QtWidgets

        app = QtWidgets.QApplication.instance()
        if app is None:
            app = QtWidgets.QApplication(sys.argv)

        # ---- build the window ----
        win = pg.GraphicsLayoutWidget(title="Range-Doppler Map (pyqtgraph)")
        win.resize(900, 700)
        win.show()

        plot_item = win.addPlot(title="Range-Doppler Map")
        plot_item.setLabel('bottom', "Doppler bin")
        plot_item.setLabel('left', "Range bin")

        FIXED_VMIN = 10.0
        FIXED_VMAX = 60.0

        # ImageItem is the fast GPU path
        img_item = pg.ImageItem()
        plot_item.addItem(img_item)

        # jet-style colour map matching previous matplotlib look
        colors = [
            (0,   0, 127),
            (0,   0, 255),
            (0, 127, 255),
            (0, 255, 255),
            (127, 255, 127),
            (255, 255, 0),
            (255, 127, 0),
            (255,   0, 0),
            (127,   0, 0),
        ]
        cmap = pg.ColorMap(pos=np.linspace(0.0, 1.0, len(colors)), color=colors)
        lut = cmap.getLookupTable(nPts=256)
        img_item.setLookupTable(lut)
        img_item.setLevels([FIXED_VMIN, FIXED_VMAX])

        # colour bar
        bar = pg.ColorBarItem(values=(FIXED_VMIN, FIXED_VMAX), colorMap=cmap,
                              label="Magnitude (dB)")
        bar.setImageItem(img_item, insert_in=plot_item)

        # frame counter overlay  (TextItem is cheap to update)
        frame_label = pg.TextItem("Frame 0", color='w', anchor=(0, 0))
        frame_label.setFont(pg.Qt.QtGui.QFont("Menlo", 14, pg.Qt.QtGui.QFont.Weight.Bold))
        frame_label.setPos(0, RD_ROWS)
        plot_item.addItem(frame_label)

        # FPS overlay
        fps_label = pg.TextItem("FPS: --", color=(200, 200, 200), anchor=(1, 0))
        fps_label.setFont(pg.Qt.QtGui.QFont("Menlo", 11))
        fps_label.setPos(RD_COLS, RD_ROWS)
        plot_item.addItem(fps_label)

        # FPS tracking for display
        plot_times = []

        # ---- timer callback: runs at display refresh ----
        def update():
            latest = None
            while not data_queue.empty():
                try:
                    latest = data_queue.get_nowait()
                except queue.Empty:
                    break
            if latest is None:
                return

            frame_number, rd_map = latest
            if rd_map.shape != (RD_ROWS, RD_COLS):
                return

            # 20*log10 — allocates a small (64x32) array, negligible cost
            rd_log = 20.0 * np.log10(rd_map + 1e-6)

            # Smooth the RD plot by upsampling (bicubic interpolation)
            import scipy.ndimage
            rd_log_smooth = scipy.ndimage.zoom(rd_log, zoom=4, order=3)

            # ImageItem expects (width, height) so transpose
            img_item.setImage(rd_log_smooth.T, autoLevels=False)
            
            # Setup image bounding rectangle to preserve original axis scale despite upsampling
            img_item.setRect(QtCore.QRectF(0, 0, RD_COLS, RD_ROWS))

            frame_label.setText(f"Frame {frame_number}")

            # Update FPS counter
            now = time.time()
            plot_times.append(now)
            # keep last 30 timestamps
            while len(plot_times) > 30:
                plot_times.pop(0)
            if len(plot_times) >= 2:
                dt = plot_times[-1] - plot_times[0]
                if dt > 0:
                    fps_label.setText(f"FPS: {(len(plot_times)-1)/dt:.1f}")

        timer = QtCore.QTimer()
        timer.timeout.connect(update)
        timer.start(1)  # 1ms -> fires as fast as Qt event loop allows (~vsync)

        # ---- run the Qt event loop (blocks until window closed) ----
        try:
            app.exec()
        except KeyboardInterrupt:
            pass

    else:
        try:
            while serial_thread.is_alive():
                serial_thread.join(timeout=1.0)
        except KeyboardInterrupt:
            print("\nStopped.")

    # ---- cleanup ----
    print("Sending STOP command...")
    try:
        ser.write(b'STOP\n')
        ser.flush()
        time.sleep(0.1)
    except:
        pass
    ser.close()


if __name__ == '__main__':
    parser = optparse.OptionParser()
    parser.add_option("-p", "--port", dest="port", type="string",
                      default="/dev/tty.usbmodem14101",
                      help="Serial port to connect [default: %default].")
    parser.add_option("-b", "--baud", dest="baud", type="int",
                      default=DEFAULT_BAUD,
                      help="Baudrate [default: %default].")
    parser.add_option("-P", "--plot", dest="plot", type="int", default=1,
                      help="Enable Live Plot (1=enable, 0=disable)")
    (options, args) = parser.parse_args()

    serial_client_radar(options.port, options.baud, options.plot == 1)
