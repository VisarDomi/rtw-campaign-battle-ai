"""Add one named bridge import to a private PE32 copy; preserve existing IATs.

This is a loader adaptation, not an engine-address discovery mechanism. Only
the known accepted EB image is admitted by prepare_image(); append_import()
is also exercised against a compiler-generated harmless PE fixture.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import struct
import uuid

SOURCE_SHA256='251c235b35ec338cf77739b996be53d824504952fb24d074910679bea432985f'
DLL_NAME='eb_battle_ai.dll'
EXPORT_NAME='EB_AI_BridgeVersion'


def align(value:int,boundary:int)->int:
    if boundary<1 or boundary&(boundary-1):raise ValueError('PE alignment must be a power of two')
    return (value+boundary-1)&~(boundary-1)


def append_import(data:bytes)->bytes:
    import pefile
    pe=pefile.PE(data=data,fast_load=False)
    if pe.FILE_HEADER.Machine!=0x14c or pe.OPTIONAL_HEADER.Magic!=0x10b:raise ValueError('Alexander bridge requires PE32/x86')
    if any(getattr(x,'dll',b'').lower()==DLL_NAME.encode() for x in getattr(pe,'DIRECTORY_ENTRY_IMPORT',[])):raise ValueError('Bridge import already present')
    file_alignment=pe.OPTIONAL_HEADER.FileAlignment;section_alignment=pe.OPTIONAL_HEADER.SectionAlignment
    header=pe.sections[-1].get_file_offset()+40
    first_data=min(s.PointerToRawData for s in pe.sections if s.SizeOfRawData)
    new_section=header+40<=min(first_data,pe.OPTIONAL_HEADER.SizeOfHeaders) and not any(data[header:header+40])
    last=pe.sections[-1]
    if not new_section and (last.PointerToRawData+last.SizeOfRawData!=len(data) or last.Characteristics&0x02000000):raise ValueError('No safe append section or unused section-header space')
    directory=pe.OPTIONAL_HEADER.DATA_DIRECTORY[1];descriptors=[]
    if directory.VirtualAddress:
        offset=pe.get_offset_from_rva(directory.VirtualAddress)
        for i in range(256):
            row=data[offset+20*i:offset+20*(i+1)]
            if len(row)!=20:raise ValueError('Truncated existing import table')
            if row==bytes(20):break
            descriptors.append(row)
        else:raise ValueError('Existing imports exceed the bound')
    raw_offset=align(len(data),file_alignment if new_section else 4)
    rva=align(max(s.VirtualAddress+max(s.Misc_VirtualSize,s.SizeOfRawData) for s in pe.sections),section_alignment) if new_section else last.VirtualAddress+raw_offset-last.PointerToRawData
    descriptor_size=(len(descriptors)+2)*20
    dll_offset=descriptor_size
    name_offset=align(dll_offset+len(DLL_NAME)+1,2)
    lookup_offset=align(name_offset+2+len(EXPORT_NAME)+1,4)
    iat_offset=lookup_offset+8;virtual_size=iat_offset+8
    raw_size=align(virtual_size if new_section else raw_offset-last.PointerToRawData+virtual_size,file_alignment)
    extra_size=raw_size if new_section else last.PointerToRawData+raw_size-raw_offset
    section=bytearray(extra_size)
    for i,row in enumerate(descriptors):section[i*20:(i+1)*20]=row
    struct.pack_into('<5I',section,len(descriptors)*20,rva+lookup_offset,0,0,rva+dll_offset,rva+iat_offset)
    section[dll_offset:dll_offset+len(DLL_NAME)+1]=DLL_NAME.encode()+b'\0'
    section[name_offset:name_offset+2+len(EXPORT_NAME)+1]=b'\0\0'+EXPORT_NAME.encode()+b'\0'
    struct.pack_into('<II',section,lookup_offset,rva+name_offset,0)
    struct.pack_into('<II',section,iat_offset,rva+name_offset,0)
    output=bytearray(data);output.extend(bytes(raw_offset-len(output)));output.extend(section)
    # A new data section contains the copied descriptor list and only our IAT.
    if new_section:
        struct.pack_into('<8s6I2HI',output,header,b'.ebai\0\0\0',virtual_size,rva,raw_size,raw_offset,0,0,0,0,0xc0000040)
        struct.pack_into('<H',output,pe.FILE_HEADER.get_field_absolute_offset('NumberOfSections'),pe.FILE_HEADER.NumberOfSections+1)
        increase=raw_size
    else:
        struct.pack_into('<I',output,last.get_field_absolute_offset('SizeOfRawData'),raw_size)
        struct.pack_into('<I',output,last.get_field_absolute_offset('Misc_VirtualSize'),max(last.Misc_VirtualSize,rva-last.VirtualAddress+virtual_size))
        increase=raw_size-last.SizeOfRawData
    struct.pack_into('<I',output,pe.OPTIONAL_HEADER.get_field_absolute_offset('SizeOfImage'),align(rva+virtual_size,section_alignment))
    struct.pack_into('<I',output,pe.OPTIONAL_HEADER.get_field_absolute_offset('SizeOfInitializedData'),pe.OPTIONAL_HEADER.SizeOfInitializedData+increase)
    struct.pack_into('<II',output,directory.get_file_offset(),rva,descriptor_size)
    struct.pack_into('<I',output,pe.OPTIONAL_HEADER.get_field_absolute_offset('CheckSum'),0)
    checked=pefile.PE(data=bytes(output),fast_load=False)
    imports=getattr(checked,'DIRECTORY_ENTRY_IMPORT',[])
    if len(imports)!=len(descriptors)+1 or imports[-1].dll!=DLL_NAME.encode() or imports[-1].imports[0].name!=EXPORT_NAME.encode():raise RuntimeError('Bridge import verification failed')
    # Existing function pointers, entry point, code and original section bytes
    # remain the old image. Only declared header fields and append space differ.
    for original,current in zip(getattr(pe,'DIRECTORY_ENTRY_IMPORT',[]),imports):
        if original.dll!=current.dll or original.struct.FirstThunk!=current.struct.FirstThunk or [(x.name,x.ordinal,x.address) for x in original.imports]!=[(x.name,x.ordinal,x.address) for x in current.imports]:raise RuntimeError('Existing imports changed')
    if checked.OPTIONAL_HEADER.AddressOfEntryPoint!=pe.OPTIONAL_HEADER.AddressOfEntryPoint:raise RuntimeError('Original entry point changed')
    for s in pe.sections:
        a=s.PointerToRawData;b=a+s.SizeOfRawData
        if bytes(output[a:b])!=data[a:b]:raise RuntimeError('Original section payload changed')
    return bytes(output)


def prepare_image(source:Path,destination:Path)->dict:
    if destination.exists() or destination.is_symlink():raise ValueError('Bridge image destination must be new')
    data=source.read_bytes()
    if hashlib.sha256(data).hexdigest()!=SOURCE_SHA256:raise ValueError('Expected the exact accepted EB executable')
    result=append_import(data)
    destination.parent.mkdir(parents=True,exist_ok=True)
    temporary=destination.with_name(destination.name+'.'+uuid.uuid4().hex+'.pending')
    with temporary.open('xb') as stream:
        stream.write(result);stream.flush();os.fchmod(stream.fileno(),0o444);os.fsync(stream.fileno())
    if temporary.read_bytes()!=result:raise RuntimeError('Private bridge image readback differs')
    # No overwrite of an existing image, including a concurrent publisher.
    os.link(temporary,destination);temporary.unlink()
    descriptor=os.open(destination.parent,os.O_DIRECTORY|os.O_RDONLY)
    try:os.fsync(descriptor)
    finally:os.close(descriptor)
    return {'source_sha256':SOURCE_SHA256,'image_sha256':hashlib.sha256(result).hexdigest(),
        'image_bytes':len(result),'dll':DLL_NAME,'bridge_export':EXPORT_NAME,'production_image_modified':False}
