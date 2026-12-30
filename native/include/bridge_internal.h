/* Internal shared declarations across the modular Win32 x86 bridge translation units.
 *
 * Modules:
 *   bridge_core.c             - Memory safety, VEH crash guard, queues, SHA-256, JSON helpers, DllMain
 *   bridge_battle.c           - Real-time 3D battle state, unit ownership, native orders, street/wall graphs
 *   bridge_hooks.c            - Engine perf patches (Sleep, weld, map clear), fairness & campaign observers
 *   bridge_campaign_read.c    - Fog-of-war-honest campaign state, economy, intelligence & UI probes
 *   bridge_campaign_actions.c - Campaign native action dispatcher (moves, build, recruit, diplomacy, saves)
 *   bridge_ipc.c              - TCP localhost JSON-line IPC server, wakeup pipe & window message pump
 */
#pragma once

#define WIN32_LEAN_AND_MEAN
#define _WIN32_WINNT 0x0601
#include <winsock2.h>
#include <windows.h>
#include <wincrypt.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <stdarg.h>
#include <stddef.h>
#include "alexander.h"
#include "minijson.h"

#define MAX_UNITS 2048
#define MAX_LINE (1024*1024)
/* Two full-stack (20v20+ reinforcement) spectator commanders can burst 100-320
 * individual orders within a few ms of the same tick; 64 overflowed on 45+49. */
#define MAX_QUEUE 1024
#define REGION_CACHE 64

typedef struct msg { char *line; struct msg *next; } msg;
typedef struct { CRITICAL_SECTION lock; msg *first,*last; unsigned int count; } queue;
typedef struct {
    uintptr_t pointer; uint32_t identity; int side,id; uint32_t original;
    int saved; float x,y; unsigned int seen;
    uintptr_t tracked;
    uint32_t initial_men;
} unit_ref;

typedef struct {
    unsigned int source,target,turn,serial,sequence;
    int armed,decision,binding_accepted;
    char expected[65],observed[65];
    unsigned char prefix[0x140];
} model_diplomacy_binding;

typedef struct {
    uintptr_t actor,record,owner,target,target_record,target_owner;
    int active,max_cost,price,money_before,guard_called,native_chance,native_roll;
} immediate_bribe_binding;

typedef struct campaign_receipt {
    char request[33],reply[1024];
    struct campaign_receipt *next;
} campaign_receipt;

typedef struct {
    unsigned int source,target,turn,decision,used;
    char signature[256];
    WCHAR message[300];
} human_diplomacy_answer;

typedef struct {
    unsigned int sequence,source,target,turn;
    char signature[256];
} human_diplomacy_request;

typedef struct {
    unsigned int source,target,turn,serial,valid;
} human_diplomacy_last_state;

typedef struct {
    uintptr_t caller;
    unsigned int count;
    char name[32];
} outside_caller_entry;

typedef void (__attribute__((thiscall)) *eb_script_tick_fn)(void *);
typedef int (__attribute__((thiscall)) *eb_script_load_fn)(void *,void *);

/* ---- Shared globals (defined in bridge_core.c or owning TU) ---- */
extern volatile LONG model_speed_up_suspended;
extern queue incoming,outgoing,campaign_incoming;
extern SOCKET network_wake_reader,network_wake_writer;
extern volatile LONG connected,release_pending,resync_pending;
extern int control_enabled,probe_only,spectator,ai_side,human_side;
extern unsigned int wanted_sides;
extern unsigned int last_logged_stage;
extern unit_ref units[MAX_UNITS];
extern int nunits,next_id;
extern unsigned int scan_generation,event_battle;
extern uint64_t last_state;
extern volatile LONG64 last_tick __attribute__((aligned(8)));
extern volatile LONG in_battle,paused;
extern volatile LONG ending_battle;
extern float previous_game_time;
extern unsigned int previous_stage;
extern FILE *log_file;
extern unsigned int port;
extern const unsigned char original_call[5];
extern tick_fn original_tick;
extern battle_end_fn original_battle_end;
extern faction_start_fn original_faction_start;
extern unsigned int campaign_event_serial;
extern int model_controller_hold_ready;
extern unsigned int model_controller_retentions;
extern int hotseat_target,hotseat_human,hotseat_taken,hotseat_complete,hotseat_busy;
extern int campaign_all_npc,campaign_native_npc,campaign_model_human;
extern int spy_result_hook_ready;
extern unsigned int spy_result_sequence;
extern int assassination_result_hook_ready;
extern unsigned int assassination_result_sequence;
extern int sabotage_result_hook_ready;
extern unsigned int sabotage_result_sequence;
extern int campaign_autoresolve_all;
extern int campaign_fight_battles;
extern int test_human_end_limit,test_human_ends;
extern int test_human_pending,player_reject_family;
extern int end_gate_hook_ready,end_gate_blocked;
extern unsigned int end_gate_sequence;
extern int diplomacy_policy_observer_ready,model_receiver_ready;
extern unsigned int diplomacy_policy_sequence,diplomacy_policy_source,diplomacy_policy_target;
extern int diplomacy_policy_result;
extern int diplomacy_policy_last_replaced;
extern model_diplomacy_binding model_diplomacy;
extern unsigned int test_save_sequence,test_save_serial;
extern int test_save_requested,test_save_result;
extern uintptr_t test_save_result_request;
extern int bootstrap_load_invoked;
extern int custom_battle_autostart,custom_battle_invoked,end_deployment_invoked,delay_continue_invoked,end_battle_prompt_invoked;
extern int terminal_fixture_invoked;
extern int human_loss_routed,human_loss_route_attempted;
extern immediate_bribe_binding immediate_bribe;
extern int bribe_hooks_ready;
extern unsigned int bribe_result_sequence;
extern uintptr_t assassin_fixture_trained_record;
extern int assassin_fixture_trained_turn;
extern uintptr_t diplomat_fixture_trained_record;
extern int diplomat_fixture_trained_turn;
extern uintptr_t sabotage_diagnostic_record;
extern char hotseat_human_name[96];
extern DWORD campaign_thread;
extern HWND campaign_window;
extern WNDPROC original_campaign_window_proc;
extern UINT campaign_message;
extern int campaign_end_pending;
extern campaign_receipt *campaign_receipts;
extern __thread int region_cache_active;
extern __thread unsigned int region_cache_count,region_cache_next;
extern __thread uintptr_t region_cache_base[REGION_CACHE],region_cache_end[REGION_CACHE];
extern __thread int named_memo_active;
extern double section_ms[8];
extern unsigned int section_calls;
extern int campaign_crash_guard_armed;
extern unsigned int null_record_writes,capture_null_skips;
extern unsigned int crash_evidence_written;

/* Hooks & performance counters (defined in bridge_hooks.c) */
extern int fast_map_clear;
extern volatile LONG64 map_clear_calls,map_clear_bytes,map_clear_ticks;
extern volatile LONG64 weld_calls,weld_fast,weld_vertices,weld_ticks,weld_checked,weld_mismatched;
extern int weld_check;
extern int short_frame_sleep,sleep_hook_installed;
extern volatile ULONGLONG last_ipc_activity;
extern int skip_switch_radar,fast_notification_close,fast_instant_moves;
extern volatile LONG radar_rebuild_skips,notif_fast_closes,instant_move_hits;
extern unsigned int city_automation_failure;
extern human_diplomacy_answer human_answers[64];
extern unsigned int human_answer_count;
extern human_diplomacy_request human_requests[64];
extern unsigned int human_request_count,human_request_sequence,human_answer_applied;
extern human_diplomacy_last_state human_diplomacy_last;
extern unsigned int model_receiver_swaps,model_receiver_skips;
extern volatile LONG ai_income_withheld_count;

/* EB background script state (defined via eb_script.h in bridge_hooks.c) */
extern eb_script_tick_fn original_script_tick,original_strat_destroy;
extern eb_script_load_fn original_script_load;
extern int eb_script_enabled,eb_script_phase;
extern unsigned int eb_script_generation,eb_script_enqueues;
extern uintptr_t eb_script_pointer;
extern int eb_script_waiting_initialization;

/* Named UI memo & profiler (defined in bridge_campaign_read.c) */
extern int region_names_ready;
extern unsigned int named_ui_calls;
extern unsigned int named_memo_count;
extern int in_campaign_request;
extern unsigned int outside_calls;
extern outside_caller_entry outside_callers[16];
extern const char *campaign_choices[8];

/* ---- bridge_core.c ---- */
void note(const char *format,...);
int readable(uintptr_t address,size_t count);
int rd(uintptr_t address,void *output,size_t count);
double qpc_ms(void);
LONG CALLBACK null_ai_record_guard(EXCEPTION_POINTERS *exception);
uint32_t u32(uintptr_t address);
uint8_t u8(uintptr_t address);
float f32(uintptr_t address);
void initialize_queue(queue *q);
void clear_queue(queue *q);
int push(queue *q,const char *line);
char *pop(queue *q);
void send_line(const char *line);
int append(char *buffer,size_t *position,const char *format,...);
int append_ui_label(char *buffer,size_t *position,uintptr_t slot);
int append_hex(char *buffer,size_t *n,const unsigned char *bytes,size_t len);
int hash_memory_bytes(const void *data,DWORD size,char hex[65]);
int file_hash_matches(const char *path,const unsigned char *expected);

/* ---- bridge_battle.c ---- */
void type_name(uintptr_t unit,char *name,size_t capacity,const char **category,const char **cls);
int building_kind(uintptr_t pointer);
int collect_buildings(uintptr_t *out,int capacity);
int get_unit_value(uintptr_t unit,unsigned int offset,int *result);
int gate_state(uintptr_t b,unsigned int *hp,unsigned int *max_hp);
void __attribute__((fastcall,force_align_arg_pointer)) hooked_tick(void *self,void *unused,unsigned char flag);
int __attribute__((fastcall,force_align_arg_pointer)) hooked_battle_end(void *self,void *unused,int reason);
int install_battle_end_hook(uintptr_t entry);

/* ---- bridge_hooks.c ---- */
int install_map_clear(void);
int install_weld(void);
int install_instant_move_hook(void);
int install_radar_skip_hook(void);
int install_sleep_probe(void);
DWORD WINAPI profile_thread(LPVOID unused);
void audit_region_owners(uintptr_t campaign);
int install_model_controller_hold(void);
int clear_model_city_automation(uintptr_t faction);
int switch_campaign_player(uintptr_t faction,const char *action);
int route_original_human_loss(uintptr_t campaign);
void __attribute__((fastcall,force_align_arg_pointer)) hooked_faction_start(void *self,void *unused);
int install_faction_start_hook(uintptr_t entry);
int install_end_gate_hook(void);
int install_diplomacy_policy_observer(void);
unsigned int controller_type(uintptr_t controller);
int __attribute__((thiscall,force_align_arg_pointer)) guarded_loot_value(void *city,uint32_t value,uint32_t *out);
void __attribute__((thiscall,force_align_arg_pointer)) guarded_capture(void *city,uint32_t a,uint32_t b,uint32_t c,uint32_t d,uint32_t e);
int hook_call(uintptr_t call,uintptr_t original,void *target);
int install_model_receiver(void);
void actor_event_name(uintptr_t record,char name[128]);
int install_spy_result_hook(void);
int install_sabotage_result_hook(void);
int install_fair_ai_income(void);
int install_assassination_result_hook(void);
int install_bribe_hooks(void);
void * __attribute__((thiscall,force_align_arg_pointer)) guarded_loading_quote_copy(void *dest,void *src);
int install_loading_quote_guard(void);
void *install_script_hook(uintptr_t entry,const unsigned char *expected,unsigned int size,void *replacement,void **original);
int install_eb_script(void);
void __attribute__((fastcall,force_align_arg_pointer)) hooked_script_tick(void *self,void *unused);
int __attribute__((fastcall,force_align_arg_pointer)) hooked_script_load(void *self,void *unused,void *stream);
void __attribute__((fastcall,force_align_arg_pointer)) hooked_strat_destroy(void *self,void *unused);

/* ---- bridge_campaign_read.c ---- */
int faction_name(uintptr_t faction,char *out);
uintptr_t owned_campaign_city(uintptr_t faction,int index);
int own_settlement_without_garrison(uintptr_t faction,uintptr_t occupant);
int ancillary_name(uintptr_t definition,char name[96]);
uintptr_t named_ancillary(uintptr_t named,unsigned int index);
int append_character_ancillaries(char *buffer,size_t *n,uintptr_t named);
uintptr_t owned_campaign_character(uintptr_t faction,int index);
int append_city_economy(char *buffer,size_t *n,uintptr_t city,uintptr_t faction);
void index_region_settlements(uintptr_t campaign);
void region_settlement_name(uintptr_t campaign,unsigned int region,char name[96]);
int append_city_trade(char *buffer,size_t *n,uintptr_t city);
int append_city_queues(char *buffer,size_t *n,uintptr_t city);
int append_city_walls(char *buffer,size_t *n,uintptr_t city);
int append_city_buildings(char *buffer,size_t *n,uintptr_t city);
int append_city_governance(char *buffer,size_t *n,uintptr_t city,uintptr_t faction);
uintptr_t __attribute__((noinline)) named_campaign_ui(const char *name);
uintptr_t named_campaign_ui_timed(const char *name);
uintptr_t owned_tax_control(uintptr_t city,int *enabled);
int visible_army_cards(uintptr_t army,uintptr_t visible[20]);
uintptr_t owned_garrison_cards(uintptr_t city,uintptr_t faction,unsigned int *selected_count);
int army_roster_hash(uintptr_t army,char hex[65]);
int canonical_proposal_hash(uintptr_t proposal,char hex[65]);
uintptr_t owned_campaign_army(uintptr_t faction,uintptr_t wanted);
unsigned int negotiation_rows(uintptr_t root,uintptr_t rows[256]);
int displayed_unit_handle(uintptr_t army,uintptr_t wanted,uint32_t handle[4]);
int construction_preview(uintptr_t city,int index,uint32_t *description,char *type,unsigned char *flags);
int recruitment_preview(uintptr_t city,int index,unsigned char *description,char *type,unsigned char *flags);
int near_owned_position(uintptr_t faction,int x,int y);
unsigned char *copy_faction_fog(uintptr_t faction,unsigned int *width,unsigned int *height);
int detected_character(uintptr_t faction,uintptr_t character);
int character_on_map(uintptr_t character);
int constant_model_type(uintptr_t model,unsigned int *type);
int passive_character_visible(uintptr_t faction,uintptr_t character);
int observation_state_hash(uintptr_t faction,char digest[65]);
int visible_campaign_target(uintptr_t faction,uintptr_t target,int character);
int own_spy_inside_city(uintptr_t faction,uintptr_t city);
unsigned int own_assassin_positions(uintptr_t faction,int *xs,int *ys,unsigned int limit);
int near_own_assassin(int x,int y,const int *xs,const int *ys,unsigned int count);
int perceived_assassination_target(uintptr_t campaign,uintptr_t viewer,uintptr_t target);
int city_has_sabotage_target(uintptr_t city);
float cargo_unit_movement_min(uintptr_t cargo);
int component_trait_level(uintptr_t record,const char *wanted);
int native_agent_bribe_quote(uintptr_t faction,uintptr_t target);
int append_enemy_intelligence(char *buffer,size_t *n,uintptr_t viewer,uintptr_t army,uintptr_t city);
uintptr_t ready_campaign_button(const char *name);
int invoke_campaign_button(const char *name);
int select_campaign_tab(const char *name);
uintptr_t owned_garrison_unit(uintptr_t city,int index);
int retrain_quote(uintptr_t city,uintptr_t unit,uint32_t *quote);
uintptr_t ready_postbattle_result(void);
int current_is_original_human(uintptr_t campaign,uintptr_t faction);
uintptr_t current_save_result_scroll(void);
void observe_test_save_result(void);
uintptr_t family_response_button(uintptr_t root,int accept);
uintptr_t ready_player_family_reject(uintptr_t campaign,uintptr_t faction);
int append_family_probe(char *buffer,size_t *n);
int append_icon_probe(char *buffer,size_t *n);
uintptr_t ready_test_notification(uintptr_t campaign,uintptr_t faction);
int known_test_report(unsigned int type);
uintptr_t pending_test_report(uintptr_t campaign,uintptr_t faction);
int passive_notification_type(unsigned int type);
uintptr_t queued_test_notification(uintptr_t campaign,uintptr_t faction);
int test_report_can_open(uintptr_t icon);
const char *test_report_blocker(uintptr_t icon);
int append_test_report(char *buffer,size_t *n,uintptr_t campaign,uintptr_t faction);
int append_campaign_terminal(char *buffer,size_t *n,uintptr_t campaign,uintptr_t faction);
int campaign_terminal_active(void);
int river_tile(uintptr_t tile);
int heir_eligible(uintptr_t character,uintptr_t faction);
int append_character_traits(char *buffer,size_t *n,uintptr_t named,uintptr_t faction);

/* ---- bridge_campaign_actions.c ---- */
void campaign_request(const char *line);
void model_animation_speed_up(void);

/* ---- bridge_ipc.c ---- */
LRESULT __attribute__((stdcall,force_align_arg_pointer)) campaign_window_proc(HWND window,UINT message,WPARAM wparam,LPARAM lparam);
DWORD WINAPI network_thread(void *unused);
