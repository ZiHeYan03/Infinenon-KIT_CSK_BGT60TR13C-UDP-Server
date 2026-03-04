#!/usr/bin/env python
import socket
import optparse
import time
import sys
import json
import struct

BUFFER_SIZE = 50000

# IP details for the TCP server
DEFAULT_IP   = '192.168.4.1'  # IP address of the TCP server (Radar AP Default)
DEFAULT_PORT = 57345          # Port of the TCP server for data
DEFAULT_MODE = "data"

def _read_exactly(sock, num_bytes):
    buf = bytearray()
    while len(buf) < num_bytes:
        chunk = sock.recv(num_bytes - len(buf))
        if not chunk:
            raise ConnectionError("Socket closed")
        buf.extend(chunk)
    return buf

def tcp_client_radar_test(server_ip, server_port):
    print("================================================================================")
    print("TCP Client for Radar data test")
    print("================================================================================")
    print(f"Sending radar configuration. IP Address: {server_ip} Port: {server_port}")
            
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.connect((server_ip, server_port))
     
    print("Start radar device in test mode")
    s.sendall('{"radar_transmission":"test"}'.encode())
    
    while True:
        try:
            msg = s.recv(BUFFER_SIZE)
            if not msg:
                break
            print(msg.decode(errors='ignore'))
        except KeyboardInterrupt:
            break
        except Exception as e:
            print("Error:", e)
            break

def tcp_client_radar(server_ip, server_port):
    print("================================================================================")
    print("TCP Client for Radar data")
    print("================================================================================")
    print(f"Sending radar configuration. IP Address: {server_ip} Port: {server_port}")
            
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.connect((server_ip, server_port))
    except Exception as e:
        print(f"Failed to connect: {e}")
        return

    # radar data tranmission mode with presence application settings
    print("Start radar device with data transmission enabled")
    s.sendall('{"radar_transmission":"enable"}'.encode())
    
    with open("radar_data.json", "a") as f:
        while True:
            try:
                # Read exactly 9 bytes for the header
                header = _read_exactly(s, 9)
                
                cmd = header[0]
                if cmd != 1: # RADAR_DATA_COMMAND is 1
                    print(f"Unknown command {cmd}, ignoring")
                    continue
                    
                payload_length = int.from_bytes(header[1:5], 'little')
                frame_number = int.from_bytes(header[5:9], 'little')
                
                # Now read the payload
                payload = _read_exactly(s, payload_length)
                
                print(f"Received complete data frame number: {frame_number} (length {payload_length})")
                
                # Unpack 16-bit little-endian samples from the byte payload
                num_samples = payload_length // 2
                samples = list(struct.unpack(f'<{num_samples}H', payload))
                
                packet_data = {
                        "timestamp": time.time(),
                        "frame_number": frame_number,
                        "data": samples
                }
                f.write(json.dumps(packet_data) + "\n")

            except KeyboardInterrupt:
                break
            except Exception as e:
                print(f"Error receiving data: {e}")
                break

if __name__ == '__main__':
    parser = optparse.OptionParser()
    parser.add_option("-p", "--port", dest="port", type="int", default=DEFAULT_PORT, help="Port to connect on [default: %default].")
    parser.add_option("--hostname", dest="hostname", default=DEFAULT_IP, help="Hostname or IP address of the server to connect to.")
    parser.add_option("-m", "--mode", dest="mode", type="string", default=DEFAULT_MODE, help="Mode for radar: test, data.")
    (options, args) = parser.parse_args()

    if options.mode == "test":
        tcp_client_radar_test(options.hostname, options.port)
    else:
        tcp_client_radar(options.hostname, options.port)
