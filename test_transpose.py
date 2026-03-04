import json
import numpy as np
data = json.loads(open('radar_data.json').readline())['data']
data = np.array(data, dtype=np.float32)

d_raw = data.reshape((32, 128, 3))
print("Raw Antenna 1, first 4 samples:", d_raw[0, :4, 0])
print("Raw Antenna 2, first 4 samples:", d_raw[0, :4, 1])
print("Raw Antenna 3, first 4 samples:", d_raw[0, :4, 2])

d_trans = np.transpose(d_raw, (2, 0, 1))
print("Transposed Antenna 1, first 4 samples:", d_trans[0, 0, :4])
print("Transposed Antenna 2, first 4 samples:", d_trans[1, 0, :4])
print("Transposed Antenna 3, first 4 samples:", d_trans[2, 0, :4])

