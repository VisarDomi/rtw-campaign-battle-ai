"""Static campaign-map facts from the installed map files.

River tiles are impassable except at crossings. The stock selected-unit
group move from a garrison accepts a river tile as its target, and when the
group includes a general, the engine removes that general and his bodyguard
while the other units stay in the city (private runs 2026-11-17: Memphis to
(184,70), Viennos to (67,149)). Orders are never sent to a river tile.

map_features.tga marks rivers pure blue (0,0,255) and crossings cyan
(0,255,255), one pixel per campaign tile, rows from the north edge; game y
grows northward.
"""
import hashlib

RIVER=(0,0,255)


def tga_pixels(data):
    """(width, height, rows of RGB tuples, top row first) of an uncompressed true-colour TGA."""
    id_length,colour_map,kind=data[0],data[1],data[2]
    if colour_map or kind!=2:raise ValueError('Uncompressed true-colour TGA required')
    width=data[12]|data[13]<<8;height=data[14]|data[15]<<8;depth=data[16];descriptor=data[17]
    if depth not in (24,32):raise ValueError('24- or 32-bit TGA required')
    step=depth//8;start=18+id_length;rows=[]
    for row in range(height):
        offset=start+row*width*step
        rows.append([(data[offset+i*step+2],data[offset+i*step+1],data[offset+i*step]) for i in range(width)])
    if not descriptor&0x20:rows.reverse()  # stored bottom row first
    return width,height,rows


def rivers(features):
    width,height,rows=tga_pixels(features)
    tiles=sorted((x,height-1-row) for row in range(height) for x in range(width) if rows[row][x]==RIVER)
    return {'v':1,'width':width,'height':height,'rivers':[list(t) for t in tiles],
        'source_sha256':hashlib.sha256(features).hexdigest()}


def river_set(packet):
    return {tuple(t) for t in (packet or {}).get('rivers',[])}
