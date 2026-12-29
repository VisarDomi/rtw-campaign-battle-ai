/* Fixed retail Alexander x86 adapter. Addresses are local-binary observations,
 * not Remastered offsets. See eb_ai/profile.py and the retained REA evidence.
 * Calling conventions and live observations must be qualified on the exact image. */
#pragma once
#include <stdint.h>

#define AI_CALL_SITE          0x004555e1u
#define AI_ORIGINAL_TICK      0x00600598u
#define AI_BATTLE_PTR         0x02738430u
#define AI_BATTLE_OBJECT      0x016b3104u
#define AI_BATTLE_END         0x00608f4cu
#define AI_FACTION_START      0x004dcb00u
#define AI_CAMPAIGN_CONTROL   0x00d903b4u
#define AI_UI_SHORTCUT        0x00ce40c0u
#define AI_UI_SELECT_CITY     0x00ce3fa8u
#define AI_HASHED_STRING_CTOR 0x00dbe2f0u
#define AI_HASHED_STRING_DTOR 0x00dbe1f4u
#define AI_CITY_AUTO_BUILD    0x005cef9cu
#define AI_CITY_AUTO_RECRUIT  0x005cef58u
#define AI_CITY_SET_POLICY    0x005cee14u
#define AI_BUILD_VALIDATE     0x005e607cu
#define AI_CITY_QUEUE_BUILD   0x005cbfd0u
#define AI_CITY_QUEUE_RECRUIT 0x005cddf0u
#define AI_RECRUIT_VALIDATE   0x005d489cu
#define AI_RETRAIN_QUOTE      0x005cc94cu
#define AI_CITY_QUEUE_RETRAIN 0x005cdcc8u
#define AI_UI_SELECT_CHAR     0x00ce3f88u
#define AI_UI_TAB_EVENT       0x00c47d74u
#define AI_MOVE_ACTION_CTOR   0x0057b9c4u
#define AI_MOVE_ACTION_DTOR   0x0057aab8u
#define AI_PREPARE_CHAR_MOVE  0x0059762cu
#define AI_EXEC_CHAR_MOVE     0x0059f940u
#define AI_ACTION_FOR_CITY    0x00595534u
#define AI_ACTION_FOR_CHAR    0x00595058u
#define AI_PREPARE_CONTEXT    0x00595ca4u
#define AI_SIDE_BASE          0x98u
#define AI_SIDE_STRIDE        0x1c2cu
#define AI_SIDE_UNIT_ARRAY    0x1b84u
#define AI_SIDE_UNIT_COUNT    0x1b8cu
#define AI_SIDE_ARMIES        0x58u
#define AI_TRACKED_ARMY_STRIDE 0x6cu
#define AI_TRACKED_ARMY_PTR   0x4u
#define AI_ARMY_UNITS         0x5cu
#define AI_ARMY_UNIT_COUNT    0x64u
#define AI_ARMY_COMMANDER_UNIT 0xf4u
#define AI_SIDE_COUNT         0xe24cu
#define AI_UNIT_CONTROLLER    0x2cu
#define AI_UNIT_DATA          0x3cu
#define AI_UNIT_DESCRIPTION   0x50u
#define AI_UNIT_ID            0x54u
#define AI_UNIT_ALLIANCE      0x5cu
#define AI_UNIT_STATE         0x60u
#define AI_UNIT_FATIGUE       0x94u
#define AI_UNIT_MORALE        0x9cu
#define AI_UNIT_GENERAL       0x278u /* named character; captains use the army field */
#define AI_UNIT_START_MEN     0x280u
#define AI_UNIT_ALIVE_MEN     0x288u
#define AI_UNIT_MODE          0x760u
#define AI_UNIT_FORMATION     0x768u
#define AI_DATA_X             0x40u
#define AI_DATA_Y             0x48u
#define AI_DATA_HEADING       0x4cu
#define AI_ORDER_MOVE_CTOR    0x0077bee4u
#define AI_ORDER_MOVE_DEST    0x0077b140u
#define AI_ORDER_MOVE_FACING  0x0077b17cu
#define AI_ORDER_MOVE_WIDTH   0x0077b1acu
#define AI_UNIT_MOVE          0x0077d684u
#define AI_UNIT_ATTACK        0x0077f440u
#define AI_UNIT_HALT          0x00780f74u
#define AI_UNIT_WITHDRAW      0x0077f684u
#define AI_UNIT_ATTACK_BUILDING 0x0077f16cu
#define AI_UNIT_DROP_ENGINE   0x0076fbc8u
#define AI_UNIT_ABILITY_TYPE  0x00780574u
#define AI_UNIT_ABILITY_ON    0x0077b660u
#define AI_UNIT_FIRE_AT_WILL  0x0077b798u
#define AI_VF_ENGINE_TYPE     0x134u
#define AI_VF_ENGINE_COUNT    0x138u
#define AI_UNIT_SET_MODE      0x0077cbc4u
#define AI_UNIT_SET_FORMATION 0x0077fcfcu
#define AI_UNIT_ABILITY       0x0077f844u
#define AI_UNIT_POSITION      0x00777224u
#define AI_VF_HAS_MISSILES    0x26cu
#define AI_VF_AMMO_LEFT       0x28cu
#define AI_VF_AMMO_MAX        0x290u

typedef void (__attribute__((thiscall)) *tick_fn)(void *, unsigned char);
typedef int (__attribute__((thiscall)) *battle_end_fn)(void *,int);
typedef void (__attribute__((thiscall)) *ctor_fn)(void *);
typedef void (__attribute__((thiscall)) *dest_fn)(void *,const float *,int);
typedef void (__attribute__((thiscall)) *integer_fn)(void *,int);
typedef int (__attribute__((thiscall)) *getter_fn)(void *);
typedef void (__attribute__((thiscall)) *move_fn)(void *,int,int,void *,int,int);
typedef void (__attribute__((thiscall)) *attack_fn)(void *,int,int,void *,int,int);
typedef void (__attribute__((thiscall)) *building_attack_fn)(void *,int,int,void *,int);
typedef void (__attribute__((thiscall)) *halt_fn)(void *,int,int);
typedef void (__attribute__((thiscall)) *mode_fn)(void *,int,int,unsigned int);
typedef void (__attribute__((thiscall)) *position_fn)(void *,float *);
typedef void (__attribute__((thiscall)) *faction_start_fn)(void *);
