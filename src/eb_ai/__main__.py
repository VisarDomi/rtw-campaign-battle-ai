"""EB adaptation entry point; the imported commander/executor stay upstream."""
import argparse
import asyncio
import json
import logging
import os
from pathlib import Path
from eb_ai.runtime.config import game_dir, game_data_dir, runtime_dir


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest='command',required=True)
    server=commands.add_parser('serve',help='Run the original commander/executor against an EB native bridge')
    server.add_argument('--port',type=int,default=7778)
    server.add_argument('--log-directory',type=Path,default=runtime_dir() / 'logs')
    server.add_argument('--game-data',type=Path,default=game_data_dir())
    server.add_argument('--backend',choices=['codex','claude-code','claude','openai','deepseek','rule'],default='codex')
    server.add_argument('--model');server.add_argument('--effort',default='low');server.add_argument('--base-url')
    server.add_argument('--plan-interval',type=float,default=8.0)
    server.add_argument('--directive',default='',help='Optional commander objective for this session')
    server.add_argument('--spectator',action='store_true',help='Two independent commanders; requires native spectator opt-in')
    server.add_argument('--side-models',help='Spectator only: model:effort for side0,side1 (e.g. claude-haiku-5-5:low,claude-opus-5-5:xhigh)')
    server.add_argument('--custom-battle',type=Path,help='Spectator only: start this injected fixture natively (no menu input)')
    server.add_argument('--side-objectives',type=Path,help='JSON {"0": objective, "1": objective} (eb_ai/battle_objective.py)')
    server.add_argument('--game-unit',help=argparse.SUPPRESS)
    server.add_argument('--game-invocation',help=argparse.SUPPRESS)
    server.add_argument('--ready-file',type=Path,help=argparse.SUPPRESS)
    commands.add_parser('verify-upstream',help='Verify the unchanged imported Python source and attribution')
    native=commands.add_parser('build-bridge',help='Compile the Alexander x86 bridge; no game execution')
    native.add_argument('--executable',type=Path,default=game_dir() / 'RomeTW-ALX.exe')
    native.add_argument('--output',type=Path,required=True)
    image=commands.add_parser('prepare-image',help='Prepare a separate opt-in game executable; no production writes')
    image.add_argument('--source',type=Path,default=game_dir() / 'RomeTW-ALX.exe')
    image.add_argument('--output',type=Path,required=True)
    session=commands.add_parser('start',help='One bounded main-monitor AI game; shared read-only assets, no gameQueue')
    session.add_argument('--image',type=Path,required=True)
    session.add_argument('--dll',type=Path,required=True)
    session.add_argument('--seconds',type=int,required=True)
    session.add_argument('--control',action='store_true')
    session.add_argument('--spectator',action='store_true')
    session.add_argument('--raw',action='store_true',help='Start in raw observation mode even with control enabled')
    session.add_argument('--port',type=int,default=7778)
    session.add_argument('--mode',choices=['mp','sp'],default='mp',help='ebm custom roster (default), or eb campaign data')
    session.add_argument('--setup',type=Path,help='Generated custom-battle file to add only to the private game')
    session.add_argument('--campaign-observe',action='store_true',help='Private SP only: observe native faction-turn starts without campaign orders')
    session.add_argument('--campaign-battles',action='store_true',help='Private model campaign: battles may be fought by model commanders (docs/campaign-battles.md)')
    session.add_argument('--battle-fps',type=int,default=60,help='Campaign-battle sessions: frame cap (battles never run faster than real time from it)')
    session.add_argument('--campaign-map-speed',type=int,help='Private campaign sessions: campaign-map movement speed 1..255 (preferences copy only)')
    session.add_argument('--battle-speed',type=int,default=1,choices=(1,2,3),help='Campaign-battle sessions: native battle speed after deployment (1x, 2x, 6x)')
    session.add_argument('--hotseat-probe-faction',type=int,help='Private one-shot boundary proof: take one NPC turn, then restore the original human')
    session.add_argument('--campaign-all-npc',action='store_true',help='Private full season: model factions except the original human and Eleutheroi')
    session.add_argument('--campaign-native-control',action='store_true',help='Private control run: every NPC keeps stock campaign AI; no takeover or model')
    session.add_argument('--no-speed-up',action='store_true',help='Private campaign: keep the game\'s campaign speed-up preference off (measurement control)')
    session.add_argument('--campaign-all-factions',action='store_true',help='Private model campaign over every playable faction, the original human included; Eleutheroi native')
    session.add_argument('--autoresolve-all',action='store_true',help='Private campaign baseline: ordinary autoresolve for every battle, including the player')
    session.add_argument('--test-human-turns',type=int,default=0,help='Explicit private validation only: allow the trusted driver up to ten human End Seasons')
    commands.add_parser('status',help='Read the current AI session identity')
    commands.add_parser('stop',help='Stop only the retained AI session')
    commands.add_parser('stop-commander',help='Release AI control while the retained game keeps running')
    player=commands.add_parser('player',help='Qualified ordinary-player AI launch, with genuine saves and no test timeout')
    player.add_argument('--mode',choices=['sp','mp'],default='sp')
    player.add_argument('--port',type=int,default=7778)
    player.add_argument('--native-opponents',action='store_true',help='Keep original battle AI while retaining automatic EBscript activation')
    player.add_argument('--model',help='Override battle commander model for this player launch')
    player.add_argument('--effort',help='Override battle commander effort for this player launch')
    play=commands.add_parser('play',help='Start one private AI game and its attached commander')
    play.add_argument('--image',type=Path)
    play.add_argument('--dll',type=Path)
    play.add_argument('--seconds',type=int,required=True)
    play.add_argument('--port',type=int,default=7778)
    play.add_argument('--model',default='gpt-6-luna')
    play.add_argument('--effort',default='low')
    play.add_argument('--mode',choices=['mp','sp'],default='mp')
    play.add_argument('--setup',type=Path)
    play.add_argument('--spectator',action='store_true',help='Let models command both sides while you watch')
    play.add_argument('--side-models',help='Spectator only: model:effort for side0,side1')
    play.add_argument('--side-objectives',type=Path,help='Spectator only: JSON objectives per side')
    fixture=commands.add_parser('generate-setup',help='Create the zero-upgrade Seleucid fixture and hand-selected Baktrian opponent')
    fixture.add_argument('--template',type=Path,default=game_data_dir() / 'custom/yuezhi.cbt')
    fixture.add_argument('--output',type=Path,required=True)
    terrain=commands.add_parser('relocate-setup',help='Relocate an existing fixture to one exact EB custom location')
    terrain.add_argument('--template',type=Path,required=True)
    terrain.add_argument('--output',type=Path,required=True)
    terrain.add_argument('--location',required=True)
    args=parser.parse_args()
    if args.command=='relocate-setup':
        from eb_ai.runtime.custom_setup import relocate
        print(json.dumps(relocate(args.template,args.output,args.location),indent=2));return
    if args.command=='generate-setup':
        from eb_ai.runtime.custom_setup import generate
        r=generate(args.template,args.output)
        print(json.dumps({k:r[k] for k in ('output','roster_mode')}|{'cost':r['fixed']['cost'],'fixed_units':r['fixed']['slots'],'opponent_units':r['opponent']['slots']}));return
    if args.command=='start' and sum(map(bool,(args.campaign_all_npc,args.campaign_native_control,args.campaign_all_factions)))>1:parser.error('Choose one campaign control mode')
    if args.command in ('start','status','stop','play','player','stop-commander'):
        from eb_ai.runtime import session
        if args.command=='start':result=session.start(args.image,args.dll,seconds=args.seconds,control=args.control,port=args.port,raw=args.raw,mode=args.mode,setup=args.setup,spectator=args.spectator,campaign_observe=args.campaign_observe,hotseat_probe=args.hotseat_probe_faction,campaign_factions='all-npc' if args.campaign_all_npc else ('all' if args.campaign_all_factions else ('native' if args.campaign_native_control else None)),autoresolve_all=args.autoresolve_all,campaign_battles=args.campaign_battles,battle_fps=args.battle_fps,battle_speed=args.battle_speed,test_human_turns=args.test_human_turns,speed_up=not args.no_speed_up,campaign_map_speed=args.campaign_map_speed)
        elif args.command=='play':result=session.play(args.image,args.dll,seconds=args.seconds,port=args.port,model=args.model,effort=args.effort,mode=args.mode,setup=args.setup,spectator=args.spectator,side_models=args.side_models,side_objectives=args.side_objectives)
        elif args.command=='player':result=session.play_player(mode=args.mode,port=args.port,opponent_control=not args.native_opponents,model=args.model,effort=args.effort)
        elif args.command=='stop-commander':result=session.stop_commander()
        else:result=getattr(session,args.command)()
        print(json.dumps(result,indent=2));return
    if args.command=='build-bridge':
        from eb_ai.runtime.build import build
        result=build(args.executable,args.output)
        print(json.dumps({k:result[k] for k in ['dll','sha256','game_executed','native_control_qualified']}));return
    if args.command=='prepare-image':
        from eb_ai.runtime.pe import prepare_image
        print(json.dumps(prepare_image(args.source,args.output)));return
    if args.command=='verify-upstream':
        from eb_ai.runtime.upstream import verify
        print(json.dumps(verify()));return
    if not .1<=args.plan_interval<=120:parser.error('plan interval must be between0.1 and120seconds')
    os.environ['ROME_DATA']=str(args.game_data.resolve())
    from rome_ai.general import make_general
    from rome_ai import server as upstream
    if not 1<=args.port<=65535:parser.error('port must be between1 and65535')
    args.log_directory.mkdir(parents=True,exist_ok=True)
    upstream.LOG_DIR=args.log_directory.resolve()
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    if args.backend=='codex':
        from eb_ai.battle.codex_general import CodexGeneral
        from eb_ai.transport.model_choice import side_models
        sides=side_models(args.side_models) if args.side_models else None
        if sides and not args.spectator:parser.error('--side-models needs --spectator')
        objectives={}
        if args.side_objectives:
            from eb_ai.battle.battle_objective import BattleObjective
            objectives={int(k):BattleObjective.model_validate(v) for k,v in json.loads(args.side_objectives.read_text()).items()}
            (args.log_directory/'objectives.json').write_text(json.dumps({k:v.model_dump() for k,v in objectives.items()},indent=1))
        def create(side=None):
            directory=args.log_directory/('commander' if side is None else 'side-'+str(side)+'/commander')
            model,effort=sides[side] if sides else (args.model or 'gpt-6-luna',args.effort)
            return CodexGeneral(model,effort,directory=directory,directive=args.directive,objective=objectives.get(side))
        general=[create(0),create(1)] if args.spectator else create()
    elif args.spectator:parser.error('Spectator harness trials currently use the explicitly selected Codex model')
    else:general=make_general(args.backend,args.model,args.base_url,args.effort)
    from eb_ai.battle.server import serve
    if bool(args.game_unit)!=bool(args.game_invocation):parser.error('Game unit and invocation must be supplied together')
    try:asyncio.run(serve('127.0.0.1',args.port,general,args.plan_interval,args.game_unit,args.game_invocation,args.spectator,ready_file=args.ready_file,custom_battle=args.custom_battle))
    except KeyboardInterrupt:pass


if __name__=='__main__':main()
