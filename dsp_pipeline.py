import json
import math
import numpy as np
import matplotlib.pyplot as plt

# Radar and Pipeline Constants 
NUM_SAMPLES_PER_CHIRP = 128
NUM_CHIRPS_PER_FRAME = 32
NUM_ANTENNAS = 3

# Based on radar_settings.h parameters
C = 3e8 # Speed of light in m/s
LOWER_FREQ = 61020099000
UPPER_FREQ = 61479903000
BANDWIDTH = UPPER_FREQ - LOWER_FREQ # 459.804 MHz
CENTER_FREQ = (LOWER_FREQ + UPPER_FREQ) / 2
WAVELENGTH = C / CENTER_FREQ
CHIRP_REP_TIME = 6.99625e-05

RANGE_RES = C / (2 * BANDWIDTH) # ~0.326 meters
VELOCITY_RES = WAVELENGTH / (2 * NUM_CHIRPS_PER_FRAME * CHIRP_REP_TIME) # ~1.094 m/s

def process_radar_frame(frame_data, frame_number):
    
    # 1. Data Preprocessing: Convert uint16 to floats (scale by 4096.0)
    data = np.array(frame_data, dtype=np.float32) / 4096.0
    
    # CRITICAL FIX: The BGT60TR13C ADC interleaves by sample: (Chirp, Sample, Antenna)
    data = data.reshape((NUM_CHIRPS_PER_FRAME, NUM_SAMPLES_PER_CHIRP, NUM_ANTENNAS))
    
    # Transpose to match our DSP pipeline: (Antenna, Chirp, Sample) -> Shape (3, 32, 128)
    data = np.transpose(data, (2, 0, 1))
    
    # Generate Hanning window matching CMSIS-DSP
    n_array = np.arange(NUM_SAMPLES_PER_CHIRP)
    hanning_window = 0.5 * (1.0 - np.cos(2.0 * np.pi * n_array / (NUM_SAMPLES_PER_CHIRP - 1)))
    
    # 2. Range FFT
    windowed_data = data * hanning_window
    range_fft = np.fft.fft(windowed_data, axis=2)[:, :, :NUM_SAMPLES_PER_CHIRP // 2]
    
    # 3. MTI Filter (remove static background clutter)
    mean_across_chirps = np.mean(range_fft, axis=1, keepdims=True)
    range_fft -= mean_across_chirps
    
    # 4. Doppler FFT (Slow-time velocity processing)
    doppler_fft_full = np.fft.fft(range_fft, axis=1)
    
    # DOPPLER FIX: Shift DC (zero velocity) to the center of the array (index 16)
    doppler_fft_full = np.fft.fftshift(doppler_fft_full, axes=1)
    
    # 5. Non-Coherent Integration
    magnitude = np.abs(doppler_fft_full)
    range_doppler_map = np.sum(magnitude, axis=0).T  # Shape becomes (64, 32)
    
    # Force the exact DC bin to zero just in case MTI left residuals
    dc_bin = NUM_CHIRPS_PER_FRAME // 2
    range_doppler_map[:, dc_bin] = 0.0
    
    # 6. 2D CA-CFAR Target Detection
    guard_cells = 2
    training_cells = 4
    threshold_factor = 4.0 
    
    detected_targets = []
    
    for r_bin in range(guard_cells + training_cells, (NUM_SAMPLES_PER_CHIRP // 2) - (guard_cells + training_cells)):
        for d_bin in range(guard_cells + training_cells, NUM_CHIRPS_PER_FRAME - (guard_cells + training_cells)):
            
            r_start = r_bin - (guard_cells + training_cells)
            r_end   = r_bin + (guard_cells + training_cells) + 1
            d_start = d_bin - (guard_cells + training_cells)
            d_end   = d_bin + (guard_cells + training_cells) + 1
            
            window = range_doppler_map[r_start:r_end, d_start:d_end]
            
            # Mask out the guard cells and CUT
            center_r, center_d = guard_cells + training_cells, guard_cells + training_cells
            mask = np.ones(window.shape, dtype=bool)
            mask[center_r - guard_cells : center_r + guard_cells + 1, 
                 center_d - guard_cells : center_d + guard_cells + 1] = False
                 
            noise_sum = np.sum(window[mask])
            cell_count = np.sum(mask)
            average_noise = noise_sum / cell_count
            
            cut_magnitude = range_doppler_map[r_bin, d_bin]
            
            if cut_magnitude > average_noise * threshold_factor:
                detected_targets.append((r_bin, d_bin, cut_magnitude))
                
    # 7. AoA (Angle of Arrival) and 3D Calculation
    point_cloud = []
    for r_bin, d_bin, mag in detected_targets[:20]: 
        rx_peaks = doppler_fft_full[:, d_bin, r_bin]
        
        phases = np.angle(rx_peaks)
        phase_rx1, phase_rx2, phase_rx3 = phases[0], phases[1], phases[2]
        
        delta_az = phase_rx2 - phase_rx1
        delta_el = phase_rx3 - phase_rx1
        
        delta_az = (delta_az + np.pi) % (2 * np.pi) - np.pi
        delta_el = (delta_el + np.pi) % (2 * np.pi) - np.pi
        
        val_el = np.clip(delta_el / np.pi, -1.0, 1.0)
        elevation = math.asin(val_el)
        
        denom = np.pi * math.cos(elevation)
        if abs(denom) > 1e-6:
            val_az = np.clip(delta_az / denom, -1.0, 1.0)
            azimuth = math.asin(val_az)
        else:
            azimuth = 0.0
            
        R = r_bin * RANGE_RES
        
        x = R * math.cos(elevation) * math.sin(azimuth)
        y = R * math.cos(elevation) * math.cos(azimuth)
        z = R * math.sin(elevation)
        
        # Calculate true velocity from the centered Doppler shift
        centered_d_bin = d_bin - (NUM_CHIRPS_PER_FRAME // 2)
        velocity = centered_d_bin * VELOCITY_RES

        point_cloud.append({
            'range': round(R, 3),           
            'x': round(x, 3), 'y': round(y, 3), 'z': round(z, 3), 
            'velocity_m_s': round(velocity, 2), 
            'velocity_bin': d_bin            
        })

    return point_cloud
if __name__ == '__main__':
    print("Reading radar_data.json and starting 3D visualization...")
    
    # Set up interactive plotting
    plt.ion()
    fig = plt.figure(figsize=(10, 8))
    ax = fig.add_subplot(111, projection='3d')
    
    try:
        with open('radar_data.json', 'r') as f:
            for count, line in enumerate(f):
                packet = json.loads(line)
                frame_idx = packet['frame_number']
                raw_data = packet['data']
                
                # Verify exactly 12,288 samples are in the list
                if len(raw_data) == (NUM_SAMPLES_PER_CHIRP * NUM_CHIRPS_PER_FRAME * NUM_ANTENNAS):
                    targets = process_radar_frame(raw_data, frame_idx)
                    
                    # Clear previous frame
                    ax.clear()
                    
                    # Set fixed axes limits so the camera doesn't jump around
                    ax.set_xlim([-15, 15])
                    ax.set_ylim([0, 20])
                    ax.set_zlim([-15, 15])
                    
                    ax.set_xlabel('X (m) - Left/Right')
                    ax.set_ylabel('Y (m) - Distance Away')
                    ax.set_zlabel('Z (m) - Up/Down')
                    ax.set_title(f"Radar 3D Point Cloud - Frame {frame_idx} | {len(targets)} Targets")
                    
                    if targets:
                        xs = [t['x'] for t in targets]
                        ys = [t['y'] for t in targets]
                        zs = [t['z'] for t in targets]
                        velocities = [t['velocity_m_s'] for t in targets]
                        
                        # Scatter plot, color mapping the velocity (Red=Away, Blue=Towards)
                        scatter = ax.scatter(xs, ys, zs, c=velocities, cmap='coolwarm', vmin=-15, vmax=15, s=60, edgecolors='black')
                        
                    # Pause to render the frame (adjust speed here)
                    plt.pause(0.05)
                else:
                    print(f"Frame {frame_idx}: Invalid data length: {len(raw_data)} samples.")
        
        print("Finished reading file.")
        plt.ioff()
        plt.show() # Keep the window open at the end
                    
    except FileNotFoundError:
        print("Please ensure radar_data.json is in the current directory.")
    except KeyboardInterrupt:
        print("Visualization stopped.")
