"""Live systemd checks over one owned D-Bus connection; no state/time cache."""
import asyncio
try:
    from dbus_next import Message,MessageType
    from dbus_next.aio import MessageBus
except ImportError:
    Message=MessageType=MessageBus=None


class UnitStateReader:
    def __init__(self,bus,path,unit):self.bus=bus;self.path=path;self.unit=unit

    async def call(self,path,interface,member,signature,body):
        reply=await asyncio.wait_for(self.bus.call(Message(destination='org.freedesktop.systemd1',path=path,
            interface=interface,member=member,signature=signature,body=body)),5)
        if reply is None or reply.message_type!=MessageType.METHOD_RETURN:
            raise RuntimeError('Live systemd query failed: '+str(reply.error_name if reply else 'no reply'))
        return reply.body

    async def read(self, *, verify_id=False):
        # GetAll(Service) also collects unrelated resource/accounting values.
        # Query each required live identity property, without that extra work.
        # Unit Id is immutable for a systemd object path and verified on open.
        keys=([('Unit','Id')] if verify_id else [])+[('Unit','ActiveState'),('Unit','InvocationID'),('Service','MainPID')]
        values=await asyncio.gather(*(self.call(self.path,'org.freedesktop.DBus.Properties','Get','ss',
            ['org.freedesktop.systemd1.'+interface,name]) for interface,name in keys))
        state={name:value[0].value for (_,name),value in zip(keys,values)}
        if verify_id and state['Id']!=self.unit:raise RuntimeError('Live systemd unit identity differs')
        state['InvocationID']=bytes(state['InvocationID']).hex();state['MainPID']=str(state['MainPID'])
        return state

    async def close(self):
        self.bus.disconnect()
        await asyncio.wait_for(self.bus.wait_for_disconnect(),5)


async def open_unit_reader(unit):
    if MessageBus is None:
        raise RuntimeError('dbus-next is required for live systemd unit monitoring (pip install -e ".[linux-desktop]")')
    bus=MessageBus()
    reader=UnitStateReader(bus,None,unit)
    try:
        await asyncio.wait_for(bus.connect(),5)
        body=await reader.call('/org/freedesktop/systemd1','org.freedesktop.systemd1.Manager','GetUnit','s',[unit])
        reader.path=body[0]
        await reader.read(verify_id=True)
        return reader
    except BaseException:
        await reader.close();raise
