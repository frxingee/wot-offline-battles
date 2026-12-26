import json
from pathlib import Path
import sys
import unittest


PORT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PORT_ROOT / 'server'))

from server_bot_ai import (  # noqa: E402
    CLOSE_THREAT_SCORE_BONUS,
    HUMAN_TARGET_SCORE_BONUS,
    NEAREST_TARGET_SCORE_PER_METRE,
    RECENT_ATTACKER_SCORE_BONUS,
    TARGET_HEALTH_SCORE_SPAN,
    TARGET_REACH_SCORE_PER_METRE,
    BotPlanner,
    _order_signature,
)
from lan_battle_server import (  # noqa: E402
    BOT_PLANNER_INTERVAL_TICKS,
    CLIENT_BUILD_0922,
    PREBATTLE_SECONDS,
    SIMULATION_WORKER_AUTHORITY_ID,
    TICK_HZ,
    BattleState,
    Player,
    SimulationWorker,
)
from gui.mods.offline_lan_0922 import bot_gunnery  # noqa: E402
from gui.mods.offline_lan_0922.bot_runtime import (  # noqa: E402
    _overlay_live_target_pose,
)


def _profile(class_tag='SPG', roles=None):
    return {
        'class_tag': class_tag,
        'speed': 12.0,
        'dominant_role': ('artillery' if class_tag == 'SPG' else 'support'),
        'desired_range': 650.0 if class_tag == 'SPG' else 180.0,
        'fire_range': 1250.0 if class_tag == 'SPG' else 520.0,
        'roles': dict(roles or {}),
        'shells': [],
    }


def _route(route_id, points, capacity=None, class_weights=None,
           role_weights=None):
    result = {
        'id': route_id,
        'waypoints': [
            {'x': float(x), 'y': 0.0, 'z': float(z), 'hold': bool(hold)}
            for x, z, hold in points
        ],
    }
    if capacity is not None:
        result['capacity'] = int(capacity)
    if class_weights is not None:
        result['class_weights'] = dict(class_weights)
    if role_weights is not None:
        result['role_weights'] = dict(role_weights)
    return result


def _bot(bot_id, team, slot, route, class_tag='SPG', roles=None):
    return {
        'id': bot_id,
        'team': team,
        'slot': slot,
        'health': 1000,
        'profile': _profile(class_tag, roles),
        'route': route,
    }


def _state(bot_id, team, x, z):
    return {
        'id': bot_id,
        'team': team,
        'alive': True,
        'world_pose': True,
        'x': float(x),
        'y': 0.0,
        'z': float(z),
        'yaw': 0.0,
        'health': 1000,
        'max_health': 1000,
        'fire_seq': 0,
        'shell_index': 0,
        'next_shell_index': 0,
        'ammo_remaining': [20],
        'ammo_reload_pending': False,
        'reload_time': 0.0,
        'reload_duration': 20.0,
        'clip': 1,
        'clip_size': 1,
        'burst_active': False,
        'critical': {},
    }


def _weapon_state(raw, reload_time=0.0, clip=1, clip_size=1,
                  ammunition=(20,), reload_pending=False, fire_seq=0,
                  burst_active=False):
    raw.update({
        'fire_seq': int(fire_seq),
        'shell_index': 0,
        'next_shell_index': 0,
        'ammo_remaining': list(ammunition),
        'ammo_reload_pending': bool(reload_pending),
        'reload_time': float(reload_time),
        'reload_duration': 20.0,
        'clip': int(clip),
        'clip_size': int(clip_size),
        'burst_active': bool(burst_active),
    })
    return raw


def _contact(target_id, x, z, observers, class_tag='mediumTank'):
    return {
        'observing_team': 1,
        'target_kind': 'human',
        'target_id': target_id,
        'target_team': 2,
        'visible': True,
        'shootable_by_bot_ids': list(observers),
        'x': float(x),
        'y': 0.0,
        'z': float(z),
        'health': 1000,
        'max_health': 1000,
        'class_tag': class_tag,
    }


def _bot_contact(target_id, x, z, observers, class_tag='mediumTank'):
    result = _contact(target_id, x, z, observers, class_tag)
    result['target_kind'] = 'bot'
    return result


def _cover_report(bot_id, target_id, candidate_id='rock', x=12.0,
                  z=0.0):
    return {
        'bot_id': bot_id,
        'target_kind': 'human',
        'target_id': target_id,
        'candidates': [{
            'id': candidate_id,
            'position': {'x': float(x), 'y': 0.0, 'z': float(z)},
            'peek_position': {
                'x': float(x) + 6.0, 'y': 0.0, 'z': float(z) + 4.0,
            },
            'travel_distance': abs(float(x)),
            'route_alignment': 0.8,
            'enemy_occlusion': 0.9,
            'exposure': 0.1,
            'slope': 1.0,
            'water': 0.0,
            'ally_congestion': 0.0,
            'peek_feasible': True,
            'escape_feasible': True,
        }],
    }


def _capture_defense():
    return {
        'capture_bases': {
            '1': [{'id': '1:0', 'x': 0.0, 'y': 0.0, 'z': -100.0}],
            '2': [{'id': '2:0', 'x': 123.5, 'y': 0.0, 'z': 456.25}],
        },
    }


class _CountingPlanner(object):
    def __init__(self, state):
        self.state = state
        self.build_ticks = []
        self.reset_count = 0
        self.reset_round_id = None

    def build_orders(self, *unused_args, **unused_kwargs):
        self.build_ticks.append(self.state.tick)
        return {"revision": len(self.build_ticks), "orders": []}

    def reset(self, round_id=None):
        self.reset_count += 1
        self.reset_round_id = round_id


class ServerBotTacticsTests(unittest.TestCase):
    def setUp(self):
        self.route = _route('lane', [
            (0, -100, False), (0, 100, False), (0, 500, False),
        ])
        self.manifest = [_bot(
            11, 1, 0, self.route, 'mediumTank', {'support': 1.0})]
        self.manifest[0]['profile'].update({
            'armor': 120.0,
            'dominant_role': 'support',
            'desired_range': 180.0,
            'fire_range': 520.0,
        })
        self.states = [_state(11, 1, 0, 0)]

    def _report(self, planner, contacts):
        players = [
            {'id': raw['target_id'], 'team': 2, 'alive': True}
            for raw in contacts
        ]
        self.assertEqual(len(contacts), planner.report_contacts(
            contacts, planner.known_targets(self.states, players), 1.0))
        return players

    def test_order_signature_ignores_live_target_pose_before_fire_permission(self):
        order = {
            'id': 11, 'target_kind': 'human', 'target_id': 2,
            'fire_allowed': False, 'shell_index': 0,
            'combat_mode': 'advance_contact',
            'aim_position': {'x': 0.0, 'y': 1.0, 'z': 80.0},
            'face_position': {'x': 0.0, 'y': 1.0, 'z': 80.0},
            'move_position': {'x': 0.0, 'y': 1.0, 'z': 80.0},
        }
        moved = dict(order)
        moved.update({
            'aim_position': {'x': 20.0, 'y': 1.0, 'z': 70.0},
            'face_position': {'x': 20.0, 'y': 1.0, 'z': 70.0},
            'move_position': {'x': 20.0, 'y': 1.0, 'z': 70.0},
        })

        self.assertEqual(_order_signature(order), _order_signature(moved))
        for field, value in (
                ('target_id', 3),
                ('fire_allowed', True),
                ('shell_index', 1),
                ('combat_mode', 'engage')):
            changed = dict(moved)
            changed[field] = value
            with self.subTest(field=field):
                self.assertNotEqual(
                    _order_signature(order), _order_signature(changed))

    def test_recent_attacker_preempts_target_lease_and_withdraws(self):
        planner = BotPlanner()
        contacts = [
            _contact(2, 0, 260, [11]),
            _contact(3, 0, 35, [11]),
        ]
        players = self._report(planner, contacts)
        first = planner.build_orders(
            self.manifest, self.states, players, 1.0)['orders'][0]
        self.assertEqual(3, first['target_id'])

        self.assertTrue(planner.report_damage(
            11, 'player', 2, 350, 1.1))
        reaction = planner.build_orders(
            self.manifest, self.states, players, 1.1)['orders'][0]

        self.assertEqual(2, reaction['target_id'])
        self.assertEqual('under_fire_withdraw', reaction['combat_mode'])
        self.assertEqual({'x': 0.0, 'y': 0.0, 'z': -100.0},
                         reaction['move_position'])

    def test_recent_hit_holds_cover_until_exposure_window_expires(self):
        planner = BotPlanner()
        contacts = [_contact(2, 0, 260, [11])]
        players = self._report(planner, contacts)
        known_bots = planner.known_bots(self.manifest, self.states)
        known_targets = planner.known_targets(self.states, players)
        self.assertEqual(1, planner.report_affordances([{
            'bot_id': 11,
            'target_kind': 'human',
            'target_id': 2,
            'candidates': [{
                'id': 'rock',
                'position': {'x': 12.0, 'y': 0.0, 'z': 0.0},
                'peek_position': {'x': 18.0, 'y': 0.0, 'z': 4.0},
                'travel_distance': 12.0,
                'route_alignment': 0.8,
                'enemy_occlusion': 0.9,
                'exposure': 0.1,
                'slope': 1.0,
                'water': 0.0,
                'ally_congestion': 0.0,
                'peek_feasible': True,
                'escape_feasible': True,
            }],
        }], known_bots, known_targets, 1.0))
        planner.report_damage(11, 'player', 2, 350, 1.1)

        approach = planner.build_orders(
            self.manifest, self.states, players, 1.1)['orders'][0]
        self.assertEqual('take_cover', approach['combat_mode'])
        self.states[0]['x'] = 12.0
        holding = planner.build_orders(
            self.manifest, self.states, players, 1.2)['orders'][0]
        self.assertEqual('cover_hold', holding['combat_mode'])
        still_holding = planner.build_orders(
            self.manifest, self.states, players, 3.0)['orders'][0]
        self.assertEqual('cover_hold', still_holding['combat_mode'])
        peeking = planner.build_orders(
            self.manifest, self.states, players, 5.2)['orders'][0]
        self.assertEqual('cover_peek', peeking['combat_mode'])

    def test_low_health_vehicle_retreats_without_waiting_for_a_hit(self):
        planner = BotPlanner()
        contacts = [_contact(2, 0, 150, [11])]
        players = self._report(planner, contacts)
        self.states[0]['health'] = 120

        order = planner.build_orders(
            self.manifest, self.states, players, 1.0)['orders'][0]

        self.assertEqual('low_health_retreat', order['combat_mode'])
        self.assertEqual({'x': 0.0, 'y': 0.0, 'z': -100.0},
                         order['move_position'])

    def test_low_health_retreat_reaches_a_defensive_terminal(self):
        planner = BotPlanner()
        contact = _contact(2, 0, 150, [11])
        players = self._report(planner, [contact])
        self.states[0]['health'] = 120

        retreat = planner.build_orders(
            self.manifest, self.states, players, 1.0)['orders'][0]
        self.states[0].update(retreat['move_position'])
        self.assertEqual(1, planner.report_contacts(
            [contact], planner.known_targets(self.states, players), 2.0))

        holding = planner.build_orders(
            self.manifest, self.states, players, 2.0)['orders'][0]

        self.assertEqual('low_health_retreat', holding['combat_mode'])
        self.assertEqual('low_health_defend', holding['tactical_phase'])
        self.assertEqual(0.0, holding['throttle_override'])
        self.assertEqual(retreat['move_position'], holding['move_position'])
        self.assertTrue(holding['stable_hull_face'])

    def test_pending_shooter_refresh_preserves_movement_but_not_fire(self):
        planner = BotPlanner()
        contact = _contact(2, 0, 150, [11])
        players = self._report(planner, [contact])
        first = planner.build_orders(
            self.manifest, self.states, players, 1.0)['orders'][0]
        self.assertTrue(first['fire_allowed'])

        pending = _contact(2, 0, 150, [])
        self.assertEqual(1, planner.report_contacts(
            [pending], planner.known_targets(self.states, players), 1.5))
        leased = planner.build_orders(
            self.manifest, self.states, players, 1.5)['orders'][0]

        self.assertEqual(2, leased['target_id'])
        self.assertEqual(first['combat_mode'], leased['combat_mode'])
        self.assertEqual(first['move_position'], leased['move_position'])
        self.assertFalse(leased['fire_allowed'])

        self.assertEqual(1, planner.report_contacts(
            [pending], planner.known_targets(self.states, players), 3.1))
        pursuing = planner.build_orders(
            self.manifest, self.states, players, 3.1)['orders'][0]
        self.assertEqual(2, pursuing['target_id'])
        self.assertFalse(pursuing['fire_allowed'])

        self.assertEqual(1, planner.report_contacts(
            [pending], planner.known_targets(self.states, players), 6.1))
        expired = planner.build_orders(
            self.manifest, self.states, players, 6.1)['orders'][0]
        self.assertIsNone(expired['target_id'])
        self.assertEqual('route', expired['combat_mode'])

    def test_ready_shooter_preempts_a_reloading_target_lease(self):
        planner = BotPlanner()
        manifest = [
            _bot(11, 1, 0, self.route, 'mediumTank'),
            _bot(12, 1, 1, self.route, 'mediumTank'),
        ]
        states = [
            _weapon_state(_state(11, 1, 0, 0)),
            _weapon_state(_state(12, 1, 20, 0)),
        ]
        contact = _contact(2, 0, 240, [11, 12])
        contact.update({'health': 500, 'max_health': 1000})
        players = self._report(planner, [contact])

        first = dict((order['id'], order) for order in
                     planner.build_orders(
                         manifest, states, players, 1.0)['orders'])
        self.assertEqual(2, first[11]['target_id'])
        self.assertIsNone(first[12]['target_id'])

        states[0].update({
            'reload_time': 8.0,
            'ammo_reload_pending': True,
        })
        ready_only = _contact(2, 0, 240, [12])
        ready_only.update({'health': 500, 'max_health': 1000})
        self.assertEqual(1, planner.report_contacts(
            [ready_only], planner.known_targets(states, players), 1.5))
        reallocated = dict((order['id'], order) for order in
                           planner.build_orders(
                               manifest, states, players, 1.5)['orders'])

        self.assertEqual(2, reallocated[11]['target_id'])
        self.assertFalse(reallocated[11]['fire_allowed'])
        self.assertEqual(first[11]['combat_mode'],
                         reallocated[11]['combat_mode'])
        self.assertEqual(first[11]['move_position'],
                         reallocated[11]['move_position'])
        self.assertEqual(2, reallocated[12]['target_id'])
        self.assertTrue(reallocated[12]['fire_allowed'])

    def test_unavailable_weapons_do_not_consume_focus_capacity(self):
        unavailable_states = (
            (True, _weapon_state(
                _state(11, 1, 0, 0), reload_time=8.0,
                reload_pending=True)),
            (True, _weapon_state(
                _state(11, 1, 0, 0), reload_time=20.0,
                clip=0, clip_size=3, reload_pending=True)),
            (False, _weapon_state(
                _state(11, 1, 0, 0), ammunition=(0,))),
            (True, _weapon_state(_state(11, 1, 0, 0))),
        )
        unavailable_states[-1][1]['critical'] = {
            'destroyed': ['gunHealth'],
        }

        for keeps_movement_target, unavailable in unavailable_states:
            with self.subTest(state=unavailable):
                planner = BotPlanner()
                manifest = [
                    _bot(11, 1, 0, self.route, 'mediumTank'),
                    _bot(12, 1, 1, self.route, 'mediumTank'),
                ]
                states = [
                    unavailable,
                    _weapon_state(_state(12, 1, 20, 0)),
                ]
                contact = _contact(2, 0, 240, [11, 12])
                contact.update({'health': 500, 'max_health': 1000})
                players = self._report(planner, [contact])

                orders = dict((order['id'], order) for order in
                              planner.build_orders(
                                  manifest, states, players, 1.0)['orders'])

                if keeps_movement_target:
                    self.assertEqual(2, orders[11]['target_id'])
                    self.assertFalse(orders[11]['fire_allowed'])
                else:
                    self.assertIsNone(orders[11]['target_id'])
                    self.assertEqual('route', orders[11]['combat_mode'])
                    self.assertNotEqual(
                        {'x': 0.0, 'y': 0.0, 'z': 0.0},
                        orders[11]['move_position'])
                self.assertEqual(2, orders[12]['target_id'])
                self.assertTrue(orders[12]['fire_allowed'])

    def test_reloading_vehicle_uses_a_new_close_threat_for_withdrawal(self):
        planner = BotPlanner()
        states = [_weapon_state(
            _state(11, 1, 0, 0), reload_time=8.0,
            reload_pending=True)]
        contact = _contact(2, 0, 20, [11])
        players = self._report(planner, [contact])

        order = planner.build_orders(
            self.manifest, states, players, 1.0)['orders'][0]

        self.assertEqual(2, order['target_id'])
        self.assertEqual('withdraw', order['combat_mode'])
        self.assertFalse(order['fire_allowed'])

    def test_exhausted_weapon_releases_an_old_lease(self):
        planner = BotPlanner()
        manifest = [
            _bot(11, 1, 0, self.route, 'mediumTank'),
            _bot(12, 1, 1, self.route, 'mediumTank'),
        ]
        states = [
            _weapon_state(_state(11, 1, 0, 0)),
            _weapon_state(_state(12, 1, 20, 0)),
        ]
        contact = _contact(2, 0, 240, [11, 12])
        contact.update({'health': 500, 'max_health': 1000})
        players = self._report(planner, [contact])
        first = dict((order['id'], order) for order in
                     planner.build_orders(
                         manifest, states, players, 1.0)['orders'])
        self.assertEqual(2, first[11]['target_id'])

        states[0].update({
            'ammo_remaining': [0],
            'clip': 0,
        })
        ready_only = _contact(2, 0, 240, [12])
        ready_only.update({'health': 500, 'max_health': 1000})
        self.assertEqual(1, planner.report_contacts(
            [ready_only], planner.known_targets(states, players), 1.5))
        orders = dict((order['id'], order) for order in
                      planner.build_orders(
                          manifest, states, players, 1.5)['orders'])

        self.assertIsNone(orders[11]['target_id'])
        self.assertNotIn(11, planner._target_assignments)
        self.assertEqual(2, orders[12]['target_id'])
        self.assertTrue(orders[12]['fire_allowed'])

    def test_cover_movement_lease_does_not_reserve_a_firing_slot(self):
        planner = BotPlanner()
        manifest = [
            _bot(11, 1, 0, self.route, 'mediumTank'),
            _bot(12, 1, 1, self.route, 'mediumTank'),
        ]
        states = [
            _weapon_state(_state(11, 1, 0, 0)),
            _weapon_state(_state(12, 1, 20, 0)),
        ]
        initial_contact = _contact(2, 0, 150, [11])
        initial_contact.update({'health': 500, 'max_health': 1000})
        players = self._report(planner, [initial_contact])
        self.assertEqual(1, planner.report_affordances(
            [_cover_report(11, 2)], planner.known_bots(manifest, states),
            planner.known_targets(states, players), 1.0))
        approach = dict((order['id'], order) for order in
                        planner.build_orders(
                            manifest, states, players, 1.0)['orders'])
        self.assertEqual('take_cover', approach[11]['combat_mode'])
        states[0].update(approach[11]['move_position'])

        ready_only = _contact(2, 0, 150, [12])
        ready_only.update({'health': 500, 'max_health': 1000})
        self.assertEqual(1, planner.report_contacts(
            [ready_only], planner.known_targets(states, players), 2.0))
        holding = dict((order['id'], order) for order in
                       planner.build_orders(
                           manifest, states, players, 2.0)['orders'])

        self.assertEqual('cover_hold', holding[11]['combat_mode'])
        self.assertFalse(holding[11]['fire_allowed'])
        self.assertEqual(2, holding[12]['target_id'])
        self.assertTrue(holding[12]['fire_allowed'])

        peeking = dict((order['id'], order) for order in
                       planner.build_orders(
                           manifest, states, players, 4.0)['orders'])
        self.assertEqual('cover_peek', peeking[11]['combat_mode'])
        self.assertFalse(peeking[11]['fire_allowed'])
        self.assertEqual(2, peeking[12]['target_id'])
        self.assertTrue(peeking[12]['fire_allowed'])

    def test_destroyed_gun_keeps_its_movement_lease_until_repaired(self):
        planner = BotPlanner()
        manifest = [
            _bot(11, 1, 0, self.route, 'mediumTank'),
            _bot(12, 1, 1, self.route, 'mediumTank'),
        ]
        states = [
            _weapon_state(_state(11, 1, 0, 0)),
            _weapon_state(_state(12, 1, 20, 0)),
        ]
        contact = _contact(2, 0, 240, [11, 12])
        contact.update({'health': 500, 'max_health': 1000})
        players = self._report(planner, [contact])
        first = dict((order['id'], order) for order in
                     planner.build_orders(
                         manifest, states, players, 1.0)['orders'])
        self.assertEqual(2, first[11]['target_id'])

        states[0]['critical'] = {'destroyed': ['gunHealth']}
        self.assertEqual(1, planner.report_contacts(
            [contact], planner.known_targets(states, players), 1.5))
        destroyed = dict((order['id'], order) for order in
                         planner.build_orders(
                             manifest, states, players, 1.5)['orders'])
        self.assertEqual(2, destroyed[11]['target_id'])
        self.assertFalse(destroyed[11]['fire_allowed'])
        self.assertEqual(first[11]['move_position'],
                         destroyed[11]['move_position'])
        self.assertEqual(2, destroyed[12]['target_id'])
        self.assertTrue(destroyed[12]['fire_allowed'])

        states[0]['critical'] = {'destroyed': []}
        self.assertEqual(1, planner.report_contacts(
            [contact], planner.known_targets(states, players), 19.6))
        repaired = dict((order['id'], order) for order in
                        planner.build_orders(
                            manifest, states, players, 19.6)['orders'])
        self.assertEqual(2, repaired[11]['target_id'])
        self.assertTrue(repaired[11]['fire_allowed'])
        self.assertIsNone(repaired[12]['target_id'])

    def test_active_burst_keeps_focus_while_reload_is_pending(self):
        planner = BotPlanner()
        manifest = [
            _bot(11, 1, 0, self.route, 'mediumTank'),
            _bot(12, 1, 1, self.route, 'mediumTank'),
        ]
        states = [
            _weapon_state(
                _state(11, 1, 0, 0), reload_time=1.0,
                clip=2, clip_size=3, reload_pending=True,
                fire_seq=1, burst_active=True),
            _weapon_state(_state(12, 1, 20, 0)),
        ]
        contact = _contact(2, 0, 240, [11, 12])
        contact.update({'health': 500, 'max_health': 1000})
        players = self._report(planner, [contact])

        orders = dict((order['id'], order) for order in
                      planner.build_orders(
                          manifest, states, players, 1.0)['orders'])

        self.assertEqual(2, orders[11]['target_id'])
        self.assertTrue(orders[11]['fire_allowed'])
        self.assertIsNone(orders[12]['target_id'])

    def test_minor_answerable_hit_does_not_force_withdrawal(self):
        planner = BotPlanner()
        self.states[0] = _weapon_state(self.states[0])
        contact = _contact(2, 0, 150, [11])
        players = self._report(planner, [contact])
        self.assertTrue(planner.report_damage(
            11, 'player', 2, 1, 1.1))

        order = planner.build_orders(
            self.manifest, self.states, players, 1.1)['orders'][0]

        self.assertEqual(2, order['target_id'])
        self.assertTrue(order['fire_allowed'])
        self.assertNotIn(order['combat_mode'], (
            'under_fire_withdraw', 'under_fire_hold'))

    def test_minor_unanswerable_hit_uses_nearby_support(self):
        contact = _contact(2, 0, 50, [12])
        players = [{'id': 2, 'team': 2, 'alive': True}]

        unsupported = BotPlanner()
        solo_states = [_weapon_state(_state(11, 1, 0, 0))]
        self.assertEqual(1, unsupported.report_contacts(
            [contact], unsupported.known_targets(solo_states, players), 1.0))
        self.assertTrue(unsupported.report_damage(
            11, 'player', 2, 1, 1.1))
        solo = unsupported.build_orders(
            self.manifest, solo_states, players, 1.1)['orders'][0]
        self.assertEqual('under_fire_withdraw', solo['combat_mode'])

        supported = BotPlanner()
        manifest = [
            _bot(11, 1, 0, self.route, 'mediumTank'),
            _bot(12, 1, 1, self.route, 'mediumTank'),
        ]
        states = [
            _weapon_state(_state(11, 1, 0, 0)),
            _weapon_state(_state(12, 1, 0, 0)),
        ]
        self.assertEqual(1, supported.report_contacts(
            [contact], supported.known_targets(states, players), 1.0))
        self.assertTrue(supported.report_damage(
            11, 'player', 2, 1, 1.1))
        orders = dict((order['id'], order) for order in
                      supported.build_orders(
                          manifest, states, players, 1.1)['orders'])

        # Nearby idle Bot joins its engaged teammate's firing line instead
        # of retreating or continuing past the fight on its old route.
        self.assertEqual('support_join', orders[11]['combat_mode'])
        self.assertIsNone(orders[11]['target_id'])
        self.assertFalse(orders[11]['fire_allowed'])
        self.assertEqual(2, orders[12]['target_id'])
        self.assertTrue(orders[12]['fire_allowed'])

        for unavailable in ('no_lane', 'empty', 'destroyed'):
            with self.subTest(unavailable=unavailable):
                planner = BotPlanner()
                ally = _weapon_state(_state(12, 1, 0, 0))
                shooters = [12]
                if unavailable == 'no_lane':
                    shooters = []
                elif unavailable == 'empty':
                    ally.update({'ammo_remaining': [0], 'clip': 0})
                else:
                    ally['critical'] = {'destroyed': ['gunHealth']}
                blocked_contact = _contact(2, 0, 50, shooters)
                blocked_states = [
                    _weapon_state(_state(11, 1, 0, 0)), ally,
                ]
                self.assertEqual(1, planner.report_contacts(
                    [blocked_contact], planner.known_targets(
                        blocked_states, players), 1.0))
                self.assertTrue(planner.report_damage(
                    11, 'player', 2, 1, 1.1))

                blocked = dict((order['id'], order) for order in
                               planner.build_orders(
                                   manifest, blocked_states, players,
                                   1.1)['orders'])

                self.assertEqual(
                    'under_fire_withdraw', blocked[11]['combat_mode'])

    def test_dead_recent_attacker_is_cleared_before_ordering(self):
        planner = BotPlanner()
        contact = _contact(2, 0, 150, [11])
        players = self._report(planner, [contact])
        self.assertTrue(planner.report_damage(
            11, 'player', 2, 240, 1.1))
        players[0]['alive'] = False

        order = planner.build_orders(
            self.manifest, self.states, players, 1.2)['orders'][0]

        self.assertNotIn(11, planner._recent_hits)
        self.assertIsNone(order['target_id'])
        self.assertEqual('route', order['combat_mode'])

    def test_cover_waits_for_reload_and_completes_the_exposed_magazine(self):
        planner = BotPlanner()
        self.states[0] = _weapon_state(
            self.states[0], clip=3, clip_size=3)
        contact = _contact(2, 0, 150, [11])
        players = self._report(planner, [contact])
        known_bots = planner.known_bots(self.manifest, self.states)
        known_targets = planner.known_targets(self.states, players)
        self.assertEqual(1, planner.report_affordances(
            [_cover_report(11, 2)], known_bots, known_targets, 1.0))

        approach = planner.build_orders(
            self.manifest, self.states, players, 1.0)['orders'][0]
        self.assertEqual('take_cover', approach['combat_mode'])
        self.states[0].update(approach['move_position'])
        self.states[0].update({
            'reload_time': 10.0,
            'ammo_reload_pending': True,
        })
        holding = planner.build_orders(
            self.manifest, self.states, players, 2.0)['orders'][0]
        self.assertEqual('cover_hold', holding['combat_mode'])

        self.states[0]['reload_time'] = 8.0
        blocked_contact = _contact(2, 0, 150, [])
        self.assertEqual(1, planner.report_contacts(
            [blocked_contact], planner.known_targets(
                self.states, players), 4.0))
        blocked = planner.build_orders(
            self.manifest, self.states, players, 4.0)['orders'][0]
        self.assertEqual('cover_hold', blocked['combat_mode'])
        self.assertFalse(blocked['fire_allowed'])

        self.states[0].update({
            'reload_time': 0.0,
            'ammo_reload_pending': False,
        })
        peeking = planner.build_orders(
            self.manifest, self.states, players, 4.1)['orders'][0]
        self.assertEqual('cover_peek', peeking['combat_mode'])
        self.assertFalse(peeking['fire_allowed'])
        self.states[0].update(peeking['move_position'])
        at_peek = planner.build_orders(
            self.manifest, self.states, players, 4.2)['orders'][0]
        self.assertEqual('cover_peek', at_peek['combat_mode'])

        self.states[0].update({
            'fire_seq': 1,
            'clip': 2,
            'ammo_remaining': [19],
            'reload_time': 0.8,
            'reload_duration': 1.0,
            'ammo_reload_pending': True,
        })
        followup = planner.build_orders(
            self.manifest, self.states, players, 4.3)['orders'][0]
        self.assertEqual('cover_peek', followup['combat_mode'])

        self.states[0].update({
            'fire_seq': 2,
            'clip': 1,
            'ammo_remaining': [18],
            'reload_time': 0.8,
            'reload_duration': 1.0,
            'ammo_reload_pending': True,
            'burst_active': True,
        })
        bursting = planner.build_orders(
            self.manifest, self.states, players, 4.4)['orders'][0]
        self.assertEqual('cover_peek', bursting['combat_mode'])

        self.states[0].update({
            'fire_seq': 3,
            'clip': 0,
            'ammo_remaining': [17],
            'reload_time': 20.0,
            'reload_duration': 20.0,
            'burst_active': False,
        })
        returning = planner.build_orders(
            self.manifest, self.states, players, 4.5)['orders'][0]
        self.assertEqual('cover_return', returning['combat_mode'])

    def test_cover_lease_outlives_full_roster_refresh_cycle(self):
        planner = BotPlanner()
        contact = _contact(2, 0, 150, [11])
        players = self._report(planner, [contact])
        known_bots = planner.known_bots(self.manifest, self.states)
        known_targets = planner.known_targets(self.states, players)
        self.assertEqual(1, planner.report_affordances(
            [_cover_report(11, 2)], known_bots, known_targets, 1.0))
        approach = planner.build_orders(
            self.manifest, self.states, players, 1.0)['orders'][0]
        self.states[0].update(approach['move_position'])
        holding = planner.build_orders(
            self.manifest, self.states, players, 2.0)['orders'][0]
        self.assertEqual('cover_hold', holding['combat_mode'])

        self.assertEqual(1, planner.report_contacts(
            [contact], planner.known_targets(self.states, players), 11.5))
        refreshed = planner.build_orders(
            self.manifest, self.states, players, 11.5)['orders'][0]

        self.assertEqual('rock', refreshed['cover_id'])
        self.assertIn(refreshed['combat_mode'], (
            'cover_hold', 'cover_peek', 'cover_return'))

    def test_unreachable_cover_candidate_has_a_bounded_exit(self):
        planner = BotPlanner()
        contact = _contact(2, 0, 150, [11])
        players = self._report(planner, [contact])
        known_bots = planner.known_bots(self.manifest, self.states)
        known_targets = planner.known_targets(self.states, players)
        self.assertEqual(1, planner.report_affordances(
            [_cover_report(11, 2)], known_bots, known_targets, 1.0))
        first = planner.build_orders(
            self.manifest, self.states, players, 1.0)['orders'][0]
        self.assertEqual('take_cover', first['combat_mode'])

        self.assertEqual(1, planner.report_contacts(
            [contact], planner.known_targets(self.states, players), 9.2))
        terminal = planner.build_orders(
            self.manifest, self.states, players, 9.2)['orders'][0]

        self.assertNotIn(terminal['combat_mode'], (
            'take_cover', 'cover_hold', 'cover_peek', 'cover_return'))
        self.assertIn('rock', planner._cover_failures[11])

    def test_contact_free_capturer_follows_lane_before_enemy_base(self):
        planner = BotPlanner()
        defense = _capture_defense()

        approach = planner.build_orders(
            self.manifest, self.states, [], 1.0, defense)['orders'][0]

        self.assertEqual('route', approach['combat_mode'])
        self.assertEqual({'x': 0.0, 'y': 0.0, 'z': 100.0},
                         approach['move_position'])
        self.assertNotIn('capture_base_id', approach)

        self.states[0]['z'] = 100.0
        order = planner.build_orders(
            self.manifest, self.states, [], 2.0, defense)['orders'][0]

        self.assertEqual('base_capture', order['combat_mode'])
        self.assertEqual('2:0', order['capture_base_id'])
        self.assertEqual({'x': 123.5, 'y': 0.0, 'z': 456.25},
                         order['move_position'])
        self.assertEqual(order['move_position'], order['aim_position'])
        self.assertEqual(order['move_position'], order['face_position'])

    def test_capture_squad_is_capped_while_other_bots_keep_routes(self):
        planner = BotPlanner()
        manifest = [
            _bot(100 + index, 1, index, self.route, 'mediumTank')
            for index in range(15)
        ]
        states = [
            _state(bot['id'], 1, 0, index * 2)
            for index, bot in enumerate(manifest)
        ]

        approach = planner.build_orders(
            manifest, states, [], 1.0, _capture_defense())['orders']
        selected_ids = set(planner._base_capture[1]['bot_ids'])
        self.assertEqual(3, len(selected_ids))
        self.assertFalse(any(order['combat_mode'] == 'base_capture'
                             for order in approach))

        for state in states:
            state['z'] = 100.0
        orders = planner.build_orders(
            manifest, states, [], 2.0, _capture_defense())['orders']
        capture = [order for order in orders
                   if order['combat_mode'] == 'base_capture']
        screen = [order for order in orders
                  if order['combat_mode'] == 'base_screen']

        self.assertEqual(3, len(capture))
        self.assertEqual(selected_ids, {order['id'] for order in capture})
        self.assertEqual(12, len(screen))
        self.assertTrue(all(order['route_id'] == 'lane' for order in screen))
        self.assertTrue(all('capture_base_id' not in order
                            for order in screen))

    def test_capture_screen_does_not_stop_at_an_intermediate_waypoint(self):
        planner = BotPlanner()
        route = _route('long-lane', [
            (0, -100, False), (0, 0, False), (0, 100, False),
            (0, 200, False), (0, 300, False), (0, 500, False),
        ])
        manifest = [
            _bot(401 + index, 1, index, route, 'mediumTank')
            for index in range(4)
        ]
        states = [
            _state(401, 1, 0, 300),
            _state(402, 1, 0, 300),
            _state(403, 1, 0, 300),
            _state(404, 1, 0, 50),
        ]
        defense = _capture_defense()

        first = dict((order['id'], order) for order in
                     planner.build_orders(
                         manifest, states, [], 1.0, defense)['orders'])
        self.assertEqual('route', first[404]['combat_mode'])
        self.assertEqual(2, first[404]['route_index'])

        # The route advances at 13 metres, while screen arrival uses 15. A
        # vehicle inside that two-metre band at an intermediate point must
        # keep driving instead of accepting a permanent intentional hold.
        states[3]['z'] = 86.0
        intermediate = dict((order['id'], order) for order in
                            planner.build_orders(
                                manifest, states, [], 2.0,
                                defense)['orders'])
        self.assertEqual('route', intermediate[404]['combat_mode'])
        self.assertEqual(2, intermediate[404]['route_index'])
        self.assertEqual(100.0, intermediate[404]['move_position']['z'])
        self.assertIsNone(intermediate[404]['throttle_override'])

        states[3]['z'] = 100.0
        planner.build_orders(manifest, states, [], 3.0, defense)
        states[3]['z'] = 200.0
        planner.build_orders(manifest, states, [], 4.0, defense)
        states[3]['z'] = 286.0
        staged = dict((order['id'], order) for order in
                      planner.build_orders(
                          manifest, states, [], 5.0, defense)['orders'])
        self.assertEqual('base_screen', staged[404]['combat_mode'])
        self.assertEqual(4, staged[404]['route_index'])
        self.assertEqual(0.0, staged[404]['throttle_override'])

    def test_malinovka_shared_connector_advances_through_forward_corridor(self):
        graph = json.loads(
            (PORT_ROOT / 'navgraphs' / '02_malinovka.json').read_text())
        baked = next(
            route for route in graph['routes']['2']
            if route['id'] == 'central_field')
        route = _route(
            baked['id'],
            [(point[0], point[1], point[2])
             for point in baked['waypoints']])
        bot = _bot(24, 2, 0, route, 'AT-SPG')
        bot['state'] = _state(24, 2, -360.68, 104.85)
        planner = BotPlanner()
        planner._route_states[24] = {
            'index': 1,
            'route_id': 'central_field',
            'join_index': 1,
            'join_anchor': {'x': -374.0, 'y': 0.0, 'z': 110.0},
        }

        route_id, index, point, anchor, route_join = planner._route(bot, 1.0)

        self.assertEqual('central_field', route_id)
        self.assertEqual(3, index)
        self.assertEqual({'x': -282.0, 'y': 0.0, 'z': 174.0}, point)
        self.assertEqual({'x': -362.0, 'y': 0.0, 'z': 106.0}, anchor)
        self.assertFalse(route_join)

    def _malinovka_east_hill_bot(self, speed):
        """The shipped 02_malinovka team-1 slot 2 line-up and its lane.

        That slot parks at (70, -366) facing -0.73 rad while its authored first
        connector lies 184 m away at 1.83 rad off the hull - one of 246 shipped
        spawn slots, across 33 of the 41 baked maps, where the rear-facing
        filter discarded the reviewed egress.
        """
        graph = json.loads(
            (PORT_ROOT / 'navgraphs' / '02_malinovka.json').read_text())
        baked = next(
            route for route in graph['routes']['1']
            if route['id'] == 'east_hill_loop')
        route = _route(
            baked['id'],
            [(point[0], point[1], point[2])
             for point in baked['waypoints']])
        bot = _bot(24, 1, 2, route, 'mediumTank')
        bot['state'] = _state(24, 1, 70.0, -366.0)
        bot['state']['yaw'] = -0.7306
        bot['state']['speed'] = speed
        return bot

    def test_parked_spawn_yaw_keeps_the_authored_first_connector(self):
        """A parking orientation is not a travel direction."""
        planner = BotPlanner()

        route_id, index, point, unused_anchor, route_join = planner._route(
            self._malinovka_east_hill_bot(0.0), 1.0)

        self.assertEqual('east_hill_loop', route_id)
        self.assertEqual(1, index)
        self.assertEqual({'x': 234.0, 'y': 0.0, 'z': -282.0}, point)
        self.assertTrue(route_join)

    def test_a_moving_hull_still_skips_a_rear_facing_connector(self):
        """Once under way the hull yaw is a real travel direction again."""
        planner = BotPlanner()

        route_id, index, point, unused_anchor, unused_join = planner._route(
            self._malinovka_east_hill_bot(6.0), 1.0)

        self.assertEqual('east_hill_loop', route_id)
        self.assertEqual(3, index)
        self.assertEqual({'x': 430.0, 'y': 0.0, 'z': -98.0}, point)

    def test_reverse_recovery_keeps_the_nearest_connector_after_reset(self):
        """Negative speed is recovery, not a strategic travel heading."""
        planner = BotPlanner()
        bot = self._malinovka_east_hill_bot(6.0)
        unused_route, first_index, unused_point, unused_anchor, unused_join = \
            planner._route(bot, 1.0)
        self.assertEqual(3, first_index)

        planner._route_states.pop(bot['id'])
        bot['state']['speed'] = -6.0
        route_id, index, point, unused_anchor, route_join = planner._route(
            bot, 2.0)

        self.assertEqual('east_hill_loop', route_id)
        self.assertEqual(1, index)
        self.assertEqual({'x': 234.0, 'y': 0.0, 'z': -282.0}, point)
        self.assertTrue(route_join)

    def test_route_corridor_does_not_accept_lateral_or_distant_bypasses(self):
        route = _route('bounded-corridor', [
            (0, -20, False), (0, 0, False), (12, 0, False),
            (80, 80, False),
        ])
        planner = BotPlanner()

        for bot_id, x, z in ((25, 8.0, 13.1), (26, 40.0, 0.0)):
            bot = _bot(bot_id, 1, 0, route, 'mediumTank')
            bot['state'] = _state(bot_id, 1, x, z)
            planner._route_states[bot_id] = {
                'index': 1,
                'route_id': 'bounded-corridor',
                'join_index': 1,
                'join_anchor': {'x': 0.0, 'y': 0.0, 'z': -20.0},
            }

            unused_route_id, index, point, unused_anchor, unused_join = (
                planner._route(bot, 1.0))

            self.assertEqual(1, index)
            self.assertEqual({'x': 0.0, 'y': 0.0, 'z': 0.0}, point)

    def test_spgs_yield_capture_slots_to_regular_vehicles(self):
        planner = BotPlanner()
        manifest = [
            _bot(201, 1, 0, self.route, 'mediumTank'),
            _bot(202, 1, 1, self.route, 'heavyTank'),
            _bot(203, 1, 2, self.route, 'SPG'),
            _bot(204, 1, 3, self.route, 'SPG'),
            _bot(205, 1, 4, self.route, 'SPG'),
        ]
        states = [_state(bot['id'], 1, 0, 0) for bot in manifest]

        planner.build_orders(
            manifest, states, [], 1.0, _capture_defense())['orders']
        capture_ids = set(planner._base_capture[1]['bot_ids'])

        self.assertEqual({201, 202}, capture_ids)

    def test_capture_squad_is_stable_across_a_contact_cycle(self):
        planner = BotPlanner()
        manifest = [
            _bot(300 + index, 1, index, self.route, 'mediumTank')
            for index in range(5)
        ]
        states = [
            _state(bot['id'], 1, index * 25, 0)
            for index, bot in enumerate(manifest)
        ]
        defense = _capture_defense()
        planner.build_orders(manifest, states, [], 1.0, defense)
        initial_ids = set(planner._base_capture[1]['bot_ids'])
        self.assertEqual(3, len(initial_ids))

        contact = _contact(900, 0, 400, [])
        players = [{'id': 900, 'team': 2, 'alive': True}]
        self.assertEqual(1, planner.report_contacts(
            [contact], planner.known_targets(states, players), 2.0))
        engaged = planner.build_orders(
            manifest, states, players, 2.0, defense)['orders']
        self.assertFalse(any(order['combat_mode'] == 'base_capture'
                             for order in engaged))

        for state in states:
            state['z'] = (-900.0 if state['id'] in initial_ids else 450.0)
        planner.build_orders(manifest, states, players, 10.1, defense)
        resumed_ids = set(planner._base_capture[1]['bot_ids'])
        self.assertEqual(initial_ids, resumed_ids)

    def test_capture_squad_replaces_only_a_dead_member(self):
        planner = BotPlanner()
        manifest = [
            _bot(400 + index, 1, index, self.route, 'mediumTank')
            for index in range(5)
        ]
        states = [
            _state(bot['id'], 1, index * 20, 0)
            for index, bot in enumerate(manifest)
        ]
        defense = _capture_defense()
        planner.build_orders(manifest, states, [], 1.0, defense)
        initial_ids = set(planner._base_capture[1]['bot_ids'])
        lost_id = min(initial_ids)
        for state in states:
            if state['id'] == lost_id:
                state['alive'] = False
                break

        planner.build_orders(manifest, states, [], 2.0, defense)
        updated_ids = set(planner._base_capture[1]['bot_ids'])

        self.assertEqual(3, len(updated_ids))
        self.assertEqual(initial_ids - {lost_id},
                         updated_ids.intersection(initial_ids))
        self.assertNotIn(lost_id, updated_ids)

    def test_known_enemy_keeps_the_route_instead_of_starting_base_capture(self):
        planner = BotPlanner()
        contact = _contact(2, 0, 400, [])
        players = self._report(planner, [contact])
        defense = _capture_defense()

        order = planner.build_orders(
            self.manifest, self.states, players, 1.0, defense)['orders'][0]

        self.assertEqual('route', order['combat_mode'])
        self.assertNotIn('capture_base_id', order)

    def test_two_wide_enemy_lanes_trigger_crossfire_withdrawal(self):
        planner = BotPlanner()
        contacts = [
            _contact(2, -180, 70, [11]),
            _contact(3, 180, 70, [11]),
        ]
        for contact in contacts:
            contact['threatened_bot_ids'] = [11]
        players = self._report(planner, contacts)

        order = planner.build_orders(
            self.manifest, self.states, players, 1.0)['orders'][0]

        live_bot = planner._alive_bots(self.manifest, self.states)[0]
        self.assertGreaterEqual(planner._crossfire_risk(
            live_bot, list(planner._contacts[1].values())), 0.55)
        self.assertEqual('crossfire_withdraw', order['combat_mode'])

    def test_outgoing_firing_lanes_do_not_claim_incoming_crossfire(self):
        planner = BotPlanner()
        contacts = [
            _contact(2, -130, 130, [11]),
            _contact(3, 130, 130, [11]),
        ]
        players = self._report(planner, contacts)

        order = planner.build_orders(
            self.manifest, self.states, players, 1.0)['orders'][0]
        live_bot = planner._alive_bots(self.manifest, self.states)[0]

        self.assertIsNone(planner._crossfire_risk(
            live_bot, list(planner._contacts[1].values())))
        self.assertNotIn(order['combat_mode'], (
            'crossfire_withdraw', 'crossfire_hold'))

    def test_support_requires_a_ready_weapon_and_current_firing_lane(self):
        contact = _contact(2, 0, 380, [12], 'heavyTank')
        player = {'id': 2, 'team': 2, 'alive': True}
        manifest = [
            _bot(12, 1, 0, self.route, 'mediumTank', {'support': 1.0}),
            _bot(13, 1, 1, self.route, 'mediumTank', {'support': 1.0}),
        ]
        for bot in manifest:
            bot['profile'].update({
                'dominant_role': 'support', 'desired_range': 200.0,
                'fire_range': 520.0,
            })

        for reason in ('no_lane', 'reloading'):
            with self.subTest(reason=reason):
                planner = BotPlanner()
                states = [
                    _weapon_state(_state(12, 1, 0, 0)),
                    _weapon_state(_state(13, 1, 5, 0)),
                ]
                sample = dict(contact)
                if reason == 'reloading':
                    sample['shootable_by_bot_ids'] = [12, 13]
                    states[1].update({
                        'reload_time': 8.0,
                        'ammo_reload_pending': True,
                    })
                self.assertEqual(1, planner.report_contacts(
                    [sample], planner.known_targets(states, [player]), 1.0))

                orders = dict((value['id'], value) for value in
                              planner.build_orders(
                                  manifest, states, [player], 1.0)['orders'])

                self.assertIn(orders[12]['combat_mode'],
                              ('advance_contact', 'support_hold'))
                live_bots = planner._alive_bots(manifest, states)
                self.assertEqual(0.0, planner._ally_support_score(
                    live_bots[0], live_bots,
                    planner._contacts[1][('human', 2)]))

    def test_focus_capacity_uses_selected_shell_damage_with_a_spare_shot(self):
        planner = BotPlanner()
        manifest = [
            _bot(bot_id, 1, bot_id, self.route, 'mediumTank')
            for bot_id in (11, 12, 13, 14)
        ]
        for bot in manifest:
            bot['profile']['shells'] = [{
                'index': 0,
                'kind': 'ARMOR_PIERCING',
                'penetration': 200.0,
                'damage': 800.0,
            }]
        states = [
            _weapon_state(_state(bot['id'], 1, 0, 0))
            for bot in manifest
        ]
        contact = _contact(2, 0, 200, [11, 12, 13, 14])
        contact.update({
            'health': 1600,
            'max_health': 2000,
            'armor': 100.0,
        })
        player = {'id': 2, 'team': 2, 'alive': True}
        self.assertEqual(1, planner.report_contacts(
            [contact], planner.known_targets(states, [player]), 1.0))

        orders = planner.build_orders(
            manifest, states, [player], 1.0)['orders']

        self.assertEqual(3, sum(order['target_id'] == 2
                                for order in orders))

    def test_flanker_uses_ally_geometry_and_leaves_one_shooter_holding(self):
        planner = BotPlanner()
        manifest = [
            _bot(12, 1, 0, self.route, 'mediumTank', {
                'support': 1.0, 'flanker': 0.1,
            }),
            _bot(14, 1, 1, self.route, 'mediumTank', {
                'support': 0.1, 'flanker': 1.0,
            }),
        ]
        for bot in manifest:
            bot['profile'].update({
                'dominant_role': 'support', 'desired_range': 160.0,
                'fire_range': 520.0,
            })
        states = [
            _weapon_state(_state(12, 1, -80, -180)),
            _weapon_state(_state(14, 1, 0, -230)),
        ]
        contact = _contact(2, 0, 0, [12, 14])
        contact.update({'health': 2000, 'max_health': 2000})
        player = {'id': 2, 'team': 2, 'alive': True}
        self.assertEqual(1, planner.report_contacts(
            [contact], planner.known_targets(states, [player]), 1.0))

        orders = dict((order['id'], order) for order in
                      planner.build_orders(
                          manifest, states, [player], 1.0)['orders'])

        self.assertEqual('flank', orders[14]['combat_mode'])
        self.assertGreater(orders[14]['move_position']['x'], 0.0)
        self.assertNotEqual('flank', orders[12]['combat_mode'])
        self.assertTrue(orders[12]['fire_allowed'])

    def test_radio_enemy_focus_still_requires_the_recipient_firing_lane(self):
        planner = BotPlanner()
        contacts = [
            _contact(2, 0, 35, [11]),
            _contact(3, 0, 180, [11]),
        ]
        players = self._report(planner, contacts)
        team_order = {
            'command_id': '1:1:1',
            'command': 'ATTACKENEMY',
            'team': 1,
            'issuer_id': 1,
            'issued_tick': 100,
            'expires_tick': 200,
            'recipient_bot_ids': [11],
            'target_kind': 'player',
            'target_id': 3,
        }

        commanded = planner.build_orders(
            self.manifest, self.states, players, 1.0,
            team_orders=[team_order])['orders'][0]
        self.assertEqual(3, commanded['target_id'])
        self.assertEqual('ATTACKENEMY', commanded['team_command'])

        blocked = dict(contacts[1])
        blocked['shootable_by_bot_ids'] = []
        self.assertEqual(1, planner.report_contacts(
            [blocked], planner.known_targets(self.states, players), 1.1))
        fallback = planner.build_orders(
            self.manifest, self.states, players, 1.1,
            team_orders=[team_order])['orders'][0]

        self.assertEqual(2, fallback['target_id'])

    def test_radio_movement_orders_use_validated_live_positions(self):
        issuer = {
            'id': 1, 'team': 1, 'alive': True, 'world_pose': True,
            'x': 45.0, 'y': 2.0, 'z': 60.0,
        }
        base_order = {
            'command_id': '1:1:1',
            'team': 1,
            'issuer_id': 1,
            'issued_tick': 100,
            'expires_tick': 200,
            'recipient_bot_ids': [11],
        }
        cases = (
            ('FOLLOWME', 'team_follow',
             {'x': 45.0, 'y': 2.0, 'z': 42.0}),
            ('STOP', 'team_stop',
             {'x': 0.0, 'y': 0.0, 'z': 0.0}),
            ('TURNBACK', 'team_turnback',
             {'x': 0.0, 'y': 0.0, 'z': -100.0}),
        )

        for command, mode, point in cases:
            with self.subTest(command=command):
                planner = BotPlanner()
                team_order = dict(base_order, command=command)
                order = planner.build_orders(
                    self.manifest, self.states, [issuer], 1.0,
                    team_orders=[team_order])['orders'][0]

                self.assertEqual(mode, order['combat_mode'])
                self.assertEqual(point, order['move_position'])

    def test_radio_order_cannot_cross_team_or_invalid_tick_window(self):
        invalid_orders = [{
            'command_id': '1:1:1',
            'command': 'STOP',
            'team': team,
            'issuer_id': 1,
            'issued_tick': issued,
            'expires_tick': expires,
            'recipient_bot_ids': [11],
        } for team, issued, expires in ((2, 100, 200), (1, 200, 200))]

        order = BotPlanner().build_orders(
            self.manifest, self.states, [], 1.0,
            team_orders=invalid_orders)['orders'][0]

        self.assertEqual('route', order['combat_mode'])
        self.assertNotIn('team_command', order)

    def test_radio_back_to_base_uses_the_canonical_capture_base(self):
        team_order = {
            'command_id': '1:1:1',
            'command': 'BACKTOBASE',
            'team': 1,
            'issuer_id': 1,
            'issued_tick': 100,
            'expires_tick': 200,
            'recipient_bot_ids': [11],
        }
        defense = {
            'capture_bases': {
                '1': [{'id': '1:0', 'x': -25.0, 'y': 0.0, 'z': -450.0}],
            },
        }

        order = BotPlanner().build_orders(
            self.manifest, self.states, [], 1.0, defense,
            team_orders=[team_order])['orders'][0]

        self.assertEqual('team_back_to_base', order['combat_mode'])
        self.assertEqual(
            {'x': -25.0, 'y': 0.0, 'z': -450.0},
            order['move_position'])

    def test_radio_cell_order_is_forwarded_without_inventing_a_world_point(self):
        team_order = {
            'command_id': '1:1:1',
            'command': 'ATTENTIONTOCELL',
            'team': 1,
            'issuer_id': 1,
            'issued_tick': 100,
            'expires_tick': 200,
            'recipient_bot_ids': [11],
            'cell_index': 38,
        }

        order = BotPlanner().build_orders(
            self.manifest, self.states, [], 1.0,
            team_orders=[team_order])['orders'][0]

        self.assertEqual('ATTENTIONTOCELL', order['team_command'])
        self.assertEqual(38, order['team_command_cell_index'])
        self.assertEqual('route', order['combat_mode'])

    def test_radio_cell_order_moves_to_the_proved_grid_cell_center(self):
        team_order = {
            'command_id': '1:1:1',
            'command': 'ATTENTIONTOCELL',
            'team': 1,
            'issuer_id': 1,
            'issued_tick': 100,
            'expires_tick': 200,
            'recipient_bot_ids': [11],
            'cell_index': 38,
        }
        defense = {'arena_bounds': [-500.0, -500.0, 500.0, 500.0]}

        order = BotPlanner().build_orders(
            self.manifest, self.states, [], 1.0, defense,
            team_orders=[team_order])['orders'][0]

        self.assertEqual('team_attention_cell', order['combat_mode'])
        self.assertEqual(
            {'x': -150.0, 'y': 0.0, 'z': -350.0},
            order['move_position'])
        self.assertEqual(
            [-200.0, -400.0, -100.0, -300.0],
            order['move_area_bounds'])

    def test_radio_navigation_orders_replace_every_autonomous_mode(self):
        base_team_order = {
            'command_id': '1:1:1', 'team': 1, 'issuer_id': 1,
            'issued_tick': 100, 'expires_tick': 200,
            'recipient_bot_ids': [11],
        }
        issuer = {
            'id': 1, 'team': 1, 'alive': True, 'world_pose': True,
            'x': 45.0, 'y': 2.0, 'z': 60.0, 'yaw': 0.0,
        }
        defense = {
            'capture_bases': {'1': [
                {'id': '1:0', 'x': -25.0, 'y': 0.0, 'z': -450.0},
            ]},
            'arena_bounds': [-500.0, -500.0, 500.0, 500.0],
        }
        bot = {
            'id': 11, 'team': 1,
            'state': {'x': 4.0, 'y': 0.0, 'z': 6.0},
        }
        modes = (
            'engage', 'advance_contact', 'support_hold', 'flank',
            'take_cover', 'cover_hold', 'cover_peek', 'cover_return',
            'withdraw', 'base_defense', 'low_health_retreat',
            'low_health_defend', 'under_fire_withdraw', 'under_fire_hold',
            'crossfire_withdraw', 'crossfire_hold',
        )
        route_point = {'x': 0.0, 'y': 0.0, 'z': 100.0}
        turnback_point = {'x': 0.0, 'y': 0.0, 'z': -100.0}
        cases = (
            ('ATTACK', 'team_attack', route_point, None),
            ('FOLLOWME', 'team_follow',
             {'x': 45.0, 'y': 2.0, 'z': 42.0}, None),
            ('HELPME', 'team_follow',
             {'x': 45.0, 'y': 2.0, 'z': 42.0}, None),
            ('HELPMEEX', 'team_follow',
             {'x': 45.0, 'y': 2.0, 'z': 42.0}, None),
            ('STOP', 'team_stop',
             {'x': 4.0, 'y': 0.0, 'z': 6.0}, 0.0),
            ('TURNBACK', 'team_turnback', turnback_point, None),
            ('BACKTOBASE', 'team_back_to_base',
             {'x': -25.0, 'y': 0.0, 'z': -450.0}, None),
            ('ATTENTIONTOCELL', 'team_attention_cell',
             {'x': -150.0, 'y': 0.0, 'z': -350.0}, None),
        )

        for mode in modes:
            for command, expected_mode, point, throttle in cases:
                with self.subTest(mode=mode, command=command):
                    team_order = dict(
                        base_team_order, command=command, cell_index=38)
                    order = {
                        'combat_mode': mode, 'target_id': 2,
                        'aim_position': {'x': 18.0, 'y': 0.0, 'z': 4.0},
                        'route_anchor': dict(turnback_point),
                        'move_position': {'x': 12.0, 'y': 0.0, 'z': 0.0},
                        'face_position': {'x': 18.0, 'y': 0.0, 'z': 4.0},
                        'throttle_override': 0.0, 'fire_allowed': True,
                    }

                    BotPlanner._apply_team_order(
                        order, bot, team_order, [issuer], defense,
                        route_point, turnback_point)

                    self.assertEqual(expected_mode, order['combat_mode'])
                    self.assertEqual(point, order['move_position'])
                    self.assertEqual(throttle, order['throttle_override'])
                    self.assertEqual(2, order['target_id'])
                    self.assertTrue(order['fire_allowed'])
                    if command == 'ATTACK':
                        self.assertEqual(
                            {'x': 18.0, 'y': 0.0, 'z': 4.0},
                            order['face_position'])

    def test_radio_enemy_commands_keep_local_survival_priority(self):
        protected_modes = (
            'base_defense', 'low_health_retreat', 'low_health_defend',
            'under_fire_withdraw', 'under_fire_hold',
            'crossfire_withdraw', 'crossfire_hold',
        )
        bot = {
            'id': 11, 'team': 1,
            'state': {'x': 4.0, 'y': 0.0, 'z': 6.0},
        }
        for mode in protected_modes:
            for command in ('ATTACKENEMY', 'SUPPORTMEWITHFIRE'):
                with self.subTest(mode=mode, command=command):
                    team_order = {
                        'command_id': '1:1:1', 'command': command,
                        'team': 1, 'issuer_id': 1,
                        'issued_tick': 100, 'expires_tick': 200,
                        'recipient_bot_ids': [11],
                    }
                    original = {'x': 12.0, 'y': 0.0, 'z': 0.0}
                    order = {
                        'combat_mode': mode,
                        'route_anchor': {'x': 0.0, 'y': 0.0, 'z': -100.0},
                        'move_position': dict(original),
                        'throttle_override': 0.0,
                    }
                    BotPlanner._apply_team_order(
                        order, bot, team_order, [], None)
                    self.assertEqual(mode, order['combat_mode'])
                    self.assertEqual(original, order['move_position'])
                    self.assertEqual(0.0, order['throttle_override'])
                    self.assertEqual(command, order['team_command'])

    def test_turnback_uses_route_retreat_point_for_every_vehicle_role(self):
        route = _route('turnback-lane', [
            (0, -100, False), (0, 100, False),
            (0, 300, False), (0, 500, False),
        ])
        team_order = {
            'command_id': '1:1:1', 'command': 'TURNBACK',
            'team': 1, 'issuer_id': 1,
            'issued_tick': 100, 'expires_tick': 200,
            'recipient_bot_ids': [11],
        }
        for class_tag in (
                'lightTank', 'mediumTank', 'heavyTank', 'AT-SPG', 'SPG'):
            with self.subTest(class_tag=class_tag):
                planner = BotPlanner()
                manifest = [_bot(11, 1, 0, route, class_tag)]
                states = [_state(11, 1, 0, 400)]
                planner._route_states[11] = {
                    'index': 3, 'route_id': route['id'],
                    'join_index': 1,
                    'join_anchor': {'x': 0.0, 'y': 0.0, 'z': 100.0},
                }
                order = planner.build_orders(
                    manifest, states, [], 1.0,
                    team_orders=[team_order])['orders'][0]
                self.assertEqual('team_turnback', order['combat_mode'])
                self.assertEqual(
                    {'x': 0.0, 'y': 0.0, 'z': 300.0},
                    order['move_position'])
                self.assertIsNone(order['throttle_override'])
                self.assertNotIn('_route_position', order)
                self.assertNotIn('_turnback_position', order)

    def test_radio_stop_overrides_local_survival(self):
        planner = BotPlanner()
        contact = _contact(2, 0, 150, [11])
        players = self._report(planner, [contact])
        self.states[0]['health'] = 100
        team_order = {
            'command_id': '1:1:1',
            'command': 'STOP',
            'team': 1,
            'issuer_id': 1,
            'issued_tick': 100,
            'expires_tick': 200,
            'recipient_bot_ids': [11],
        }

        order = planner.build_orders(
            self.manifest, self.states, players, 1.0,
            team_orders=[team_order])['orders'][0]

        self.assertEqual('team_stop', order['combat_mode'])
        self.assertEqual(0.0, order['throttle_override'])
        self.assertEqual('STOP', order['team_command'])

    def test_radio_stop_overrides_an_urgent_base_responder(self):
        defense = {
            'bases': {'1': [
                {'id': '1:0', 'x': 0.0, 'y': 0.0, 'z': -100.0},
            ]},
            'states': {'1': {
                'points': 20, 'time_left': 60.0,
                'invaders': 1, 'stopped': False,
            }},
            'contributors': {'1': []},
            'capture_bases': {'1': [
                {'id': '1:0', 'x': 0.0, 'y': 0.0, 'z': -100.0},
            ]},
        }
        team_order = {
            'command_id': '1:1:1',
            'command': 'STOP',
            'team': 1,
            'issuer_id': 1,
            'issued_tick': 100,
            'expires_tick': 200,
            'recipient_bot_ids': [11],
        }

        order = BotPlanner().build_orders(
            self.manifest, self.states, [], 1.0, defense,
            team_orders=[team_order])['orders'][0]

        self.assertEqual('team_stop', order['combat_mode'])
        self.assertEqual(0.0, order['throttle_override'])
        self.assertEqual('STOP', order['team_command'])

    def test_nearby_ally_changes_cautious_support_advance_score(self):
        contact = _contact(2, 0, 380, [12, 13], 'heavyTank')
        player = {'id': 2, 'team': 2, 'alive': True}
        cautious = _bot(
            12, 1, 0, self.route, 'mediumTank', {'support': 1.0})
        cautious['profile'].update({
            'dominant_role': 'support', 'desired_range': 200.0,
            'fire_range': 520.0,
        })
        cautious_state = _state(12, 1, 0, 0)

        solo = BotPlanner()
        self.assertEqual(1, solo.report_contacts(
            [contact], solo.known_targets([cautious_state], [player]), 1.0))
        solo_order = solo.build_orders(
            [cautious], [cautious_state], [player], 1.0)['orders'][0]
        self.assertEqual('advance_contact', solo_order['combat_mode'])

        ally = _bot(13, 1, 1, self.route, 'mediumTank', {'support': 1.0})
        ally_state = _state(13, 1, 5, 0)
        supported = BotPlanner()
        self.assertEqual(1, supported.report_contacts(
            [contact], supported.known_targets(
                [cautious_state, ally_state], [player]), 1.0))
        orders = dict((value['id'], value) for value in
                      supported.build_orders(
                          [cautious, ally], [cautious_state, ally_state],
                          [player], 1.0)['orders'])
        self.assertEqual('advance_contact', orders[12]['combat_mode'])
        live_bots = supported._alive_bots(
            [cautious, ally], [cautious_state, ally_state])
        self.assertGreater(supported._ally_support_score(
            live_bots[0], live_bots,
            supported._contacts[1][('human', 2)]), 0.5)

    def test_support_vehicle_advances_until_inside_its_fire_range(self):
        planner = BotPlanner()
        cautious = _bot(
            12, 1, 0, self.route, 'mediumTank', {'support': 1.0})
        cautious['profile'].update({
            'armor': 120.0,
            'dominant_role': 'support',
            'desired_range': 200.0,
            'fire_range': 340.0,
        })
        state = _state(12, 1, 0, 0)
        contact = _contact(2, 0, 395, [12], 'heavyTank')
        player = {'id': 2, 'team': 2, 'alive': True}
        self.assertEqual(1, planner.report_contacts(
            [contact], planner.known_targets([state], [player]), 1.0))

        order = planner.build_orders(
            [cautious], [state], [player], 1.0)['orders'][0]

        self.assertEqual('advance_contact', order['combat_mode'])
        self.assertGreater(order['throttle_override'], 0.0)
        self.assertFalse(order['fire_allowed'])

    def test_range_hysteresis_keeps_mode_and_hull_anchor_stable(self):
        planner = BotPlanner()
        cautious = _bot(
            12, 1, 0, self.route, 'mediumTank', {'support': 1.0})
        cautious['profile'].update({
            'armor': 120.0,
            'dominant_role': 'support',
            'desired_range': 200.0,
            'fire_range': 520.0,
        })
        state = _state(12, 1, 0, 0)
        player = {'id': 2, 'team': 2, 'alive': True}
        far_limit = 200.0 * (
            1.08 + planner._personality(12)['caution'] * 0.18)

        def order_at(now, distance):
            contact = _contact(2, 0, distance, [12], 'heavyTank')
            self.assertEqual(1, planner.report_contacts(
                [contact], planner.known_targets([state], [player]), now))
            return planner.build_orders(
                [cautious], [state], [player], now)['orders'][0]

        outside = order_at(1.0, far_limit + 0.5)
        inside_band = order_at(2.1, far_limit - 0.5)
        inside = order_at(3.2, far_limit - 25.0)
        outside_band = order_at(4.3, far_limit + 0.5)

        self.assertEqual('advance_contact', outside['combat_mode'])
        self.assertEqual('advance_contact', inside_band['combat_mode'])
        self.assertEqual('engage', inside['combat_mode'])
        self.assertEqual('engage', outside_band['combat_mode'])
        self.assertTrue(inside['stable_hull_face'])
        self.assertTrue(outside_band['stable_hull_face'])

    def test_stationary_armored_turreted_vehicle_angles_without_moving(self):
        planner = BotPlanner()
        contacts = [_contact(2, 0, 150, [11])]
        players = self._report(planner, contacts)

        order = planner.build_orders(
            self.manifest, self.states, players, 1.0)['orders'][0]

        self.assertEqual('engage', order['combat_mode'])
        self.assertEqual(0.0, order['throttle_override'])
        self.assertGreaterEqual(abs(order['hull_angle_degrees']), 12.0)
        self.assertLessEqual(abs(order['hull_angle_degrees']), 30.0)
        self.assertNotEqual(order['aim_position'], order['face_position'])

        moved_target = {
            'alive': True, 'visible': True,
            'position': (30.0, 0.0, 170.0),
        }
        live = _overlay_live_target_pose(
            order, moved_target, (0.0, 0.0, 0.0))
        self.assertEqual(moved_target['position'], live['aim_position'])
        self.assertNotEqual(live['aim_position'], live['face_position'])
        with self.assertRaises(ValueError):
            _overlay_live_target_pose(
                dict(order, hull_angle_degrees=90.0), moved_target,
                (0.0, 0.0, 0.0))

        td_manifest = [_bot(
            21, 1, 0, self.route, 'AT-SPG', {'brawler': 1.0})]
        td_manifest[0]['profile'].update({
            'armor': 240.0, 'dominant_role': 'brawler',
            'desired_range': 180.0, 'fire_range': 520.0,
        })
        td_state = [_state(21, 1, 0, 0)]
        td_contact = [_contact(2, 0, 150, [21])]
        td_planner = BotPlanner()
        self.assertEqual(1, td_planner.report_contacts(
            td_contact, td_planner.known_targets(td_state, players), 1.0))
        td_order = td_planner.build_orders(
            td_manifest, td_state, players, 1.0)['orders'][0]
        self.assertNotIn('hull_angle_degrees', td_order)
        self.assertEqual(td_order['aim_position'], td_order['face_position'])

    def test_server_damage_accounting_forwards_hostile_bot_threat(self):
        clock = lambda: 12.5
        state = BattleState(clock=clock)
        state.players[1] = Player(
            1, None, ('test', 0), team=2, connected=True)
        state.bot_states[11] = {'id': 11, 'team': 1}
        received = []
        state.bot_planner.report_damage = lambda *values: received.append(
            values) or True

        state._record_damage(
            ('player', 1), ('bot', 11), 175, {})

        self.assertEqual([(11, 'player', 1, 175, 12.5)], received)

    def test_global_planning_runs_at_one_hz_while_worker_snapshots_stay_30_hz(self):
        state = BattleState()
        state.client_build = CLIENT_BUILD_0922
        state.phase = 'battle'
        state.bot_authority_id = SIMULATION_WORKER_AUTHORITY_ID
        planner = _CountingPlanner(state)
        state.bot_planner = planner
        snapshots = []
        worker = SimulationWorker(None, ('test', 0))
        worker.offer_reliable = (
            lambda message: snapshots.append(message) or True)
        worker.offer_snapshot = (
            lambda message: snapshots.append(message) or True)
        state.simulation_worker = worker

        for unused in range(BOT_PLANNER_INTERVAL_TICKS + 1):
            state.tick_once(1.0 / TICK_HZ)

        self.assertEqual(
            [1, 1 + BOT_PLANNER_INTERVAL_TICKS], planner.build_ticks)
        self.assertEqual(BOT_PLANNER_INTERVAL_TICKS + 1, state.tick)
        self.assertEqual(
            list(range(1, BOT_PLANNER_INTERVAL_TICKS + 2)),
            [message['server_tick'] for message in snapshots])

    def test_first_live_tick_replans_immediately_after_round_reset(self):
        state = BattleState()
        state.client_build = CLIENT_BUILD_0922
        state.phase = 'battle'
        planner = _CountingPlanner(state)
        state.bot_planner = planner

        state.tick_once(1.0 / TICK_HZ)
        for unused in range(BOT_PLANNER_INTERVAL_TICKS - 1):
            state.tick_once(1.0 / TICK_HZ)
        self.assertEqual([1], planner.build_ticks)

        state._reset_round()
        state.phase = 'battle'
        state.tick_once(1.0 / TICK_HZ)

        self.assertEqual(1, planner.reset_count)
        self.assertEqual([1, 1], planner.build_ticks)

    def test_observation_and_damage_memory_survive_skipped_plan_ticks(self):
        state = BattleState()
        state.client_build = CLIENT_BUILD_0922
        state.phase = 'battle'
        prebattle_ticks = int(round(PREBATTLE_SECONDS * TICK_HZ))
        state.tick = prebattle_ticks
        state.bot_authority_id = SIMULATION_WORKER_AUTHORITY_ID
        state.bot_manifest_authority_id = SIMULATION_WORKER_AUTHORITY_ID
        state.bot_manifest = list(self.manifest)
        state.bot_states = {11: dict(self.states[0])}
        target = Player(
            2, None, ('test', 0), team=2, connected=True,
            participating=True)
        target.offer_reliable = lambda unused_message: True
        target.offer_snapshot = lambda unused_message: True
        state.players[2] = target
        build_ticks = []
        build_orders = state.bot_planner.build_orders

        def record_build(*args, **kwargs):
            build_ticks.append(state.tick)
            return build_orders(*args, **kwargs)

        state.bot_planner.build_orders = record_build
        state.tick_once(1.0 / TICK_HZ)
        relay = state.update_bot_observation(
            SIMULATION_WORKER_AUTHORITY_ID, {
                'type': 'bot_observation', 'round_id': state.round_id,
                'contacts': [{
                    'observing_team': 1, 'target_kind': 'human',
                    'target_id': 2, 'target_team': 2,
                    'visible': True, 'fresh': True, 'time_left': 10.0,
                    'visible_by_bot_ids': [11],
                    'visible_by_player_ids': [],
                    'shootable_by_bot_ids': [11],
                    'x': 0.0, 'y': 0.0, 'z': 150.0,
                    'health': 1000, 'max_health': 1000,
                }],
                'affordances': [],
            })
        state._record_damage(
            ('player', 2), ('bot', 11), 75, {})

        self.assertIsInstance(relay, dict)
        self.assertIn(('human', 2), state.bot_planner._contacts[1])
        self.assertEqual(
            ('human', 2),
            state.bot_planner._recent_hits[11]['attacker'])
        for unused in range(BOT_PLANNER_INTERVAL_TICKS - 1):
            state.tick_once(1.0 / TICK_HZ)
        self.assertEqual([prebattle_ticks + 1], build_ticks)

        state.tick_once(1.0 / TICK_HZ)

        self.assertEqual(
            [prebattle_ticks + 1,
             prebattle_ticks + 1 + BOT_PLANNER_INTERVAL_TICKS],
            build_ticks)
        order = next(
            order for order in state.bot_orders['orders']
            if order['id'] == 11)
        self.assertEqual(2, order['target_id'])


class ServerBotCompetenceTests(unittest.TestCase):
    """The rating gates which tactics a Bot actually reaches for."""

    def setUp(self):
        self.route = _route('lane', [
            (0, -100, False), (0, 100, False), (0, 500, False),
        ])
        self.manifest = [_bot(
            11, 1, 0, self.route, 'mediumTank', {'support': 1.0})]
        self.manifest[0]['profile'].update({
            'armor': 120.0,
            'dominant_role': 'support',
            'desired_range': 180.0,
            'fire_range': 520.0,
        })
        self.states = [_state(11, 1, 0, 0)]

    def _rate(self, rating):
        self.manifest[0]['skill_rating'] = rating

    def _report(self, planner, contacts):
        players = [
            {'id': raw['target_id'], 'team': 2, 'alive': True}
            for raw in contacts
        ]
        self.assertEqual(len(contacts), planner.report_contacts(
            contacts, planner.known_targets(self.states, players), 1.0))
        return players

    def _cover_ladder(self, planner, players):
        modes = []
        for index, now in enumerate((1.1, 1.2, 3.0, 5.2)):
            if index == 1:
                self.states[0]['x'] = 12.0
            modes.append(planner.build_orders(
                self.manifest, self.states, players, now)['orders'][0][
                    'combat_mode'])
        return modes

    def _armed_cover(self, planner, players):
        known_bots = planner.known_bots(self.manifest, self.states)
        known_targets = planner.known_targets(self.states, players)
        self.assertEqual(1, planner.report_affordances(
            [_cover_report(11, 2)], known_bots, known_targets, 1.0))
        planner.report_damage(11, 'player', 2, 350, 1.1)

    def test_an_unrated_manifest_entry_keeps_full_competence(self):
        """A missing rating is a plumbing failure, not a weak Bot."""
        planner = BotPlanner()
        self.assertEqual(
            1.0, planner._alive_bots(self.manifest, self.states)[0]['rating'])

    def test_a_published_rating_reaches_the_live_bot_row(self):
        planner = BotPlanner()
        self._rate(0.25)
        self.assertEqual(
            0.25, planner._alive_bots(self.manifest, self.states)[0]['rating'])

    def test_a_tier_name_alone_is_read_at_its_own_anchor(self):
        planner = BotPlanner()
        self.manifest[0]['skill'] = 'rookie'
        self.assertEqual(
            0.0, planner._alive_bots(self.manifest, self.states)[0]['rating'])

    def test_a_complete_bot_still_works_its_way_through_cover(self):
        planner = BotPlanner()
        self._rate(1.0)
        contacts = [_contact(2, 0, 260, [11])]
        players = self._report(planner, contacts)
        self._armed_cover(planner, players)

        self.assertEqual(
            ['take_cover', 'cover_hold', 'cover_hold', 'cover_peek'],
            self._cover_ladder(planner, players))

    def test_a_hopeless_bot_never_reaches_for_cover(self):
        planner = BotPlanner()
        self._rate(0.0)
        contacts = [_contact(2, 0, 260, [11])]
        players = self._report(planner, contacts)
        self._armed_cover(planner, players)

        for mode in self._cover_ladder(planner, players):
            self.assertNotIn(mode, ('take_cover', 'cover_hold', 'cover_peek',
                                    'cover_return'))

    def test_a_hopeless_bot_keeps_fighting_where_it_stands_after_a_hit(self):
        planner = BotPlanner()
        self._rate(0.0)
        contacts = [_contact(2, 0, 150, [11])]
        players = self._report(planner, contacts)
        self.assertTrue(planner.report_damage(11, 'player', 2, 100, 1.1))

        order = planner.build_orders(
            self.manifest, self.states, players, 1.1)['orders'][0]

        self.assertEqual('engage', order['combat_mode'])

    def test_a_hopeless_bot_does_not_turn_on_whoever_shot_it(self):
        planner = BotPlanner()
        self._rate(0.0)
        contacts = [
            _contact(2, 0, 260, [11]),
            _contact(3, 0, 35, [11]),
        ]
        players = self._report(planner, contacts)
        first = planner.build_orders(
            self.manifest, self.states, players, 1.0)['orders'][0]
        self.assertEqual(3, first['target_id'])
        self.assertTrue(planner.report_damage(11, 'player', 2, 240, 1.1))

        reaction = planner.build_orders(
            self.manifest, self.states, players, 1.1)['orders'][0]

        self.assertEqual(3, reaction['target_id'])

    def test_a_point_blank_enemy_is_answered_at_every_competence(self):
        """Self-defence is not a tactic a Bot has to have learned."""
        for rating in (0.0, 1.0):
            planner = BotPlanner()
            self._rate(rating)
            contacts = [
                _contact(2, 0, 300, [11]),
                _contact(3, 0, 30, [11]),
            ]
            players = self._report(planner, contacts)
            order = planner.build_orders(
                self.manifest, self.states, players, 1.0)['orders'][0]
            self.assertEqual(3, order['target_id'], rating)

    def test_a_hopeless_bot_fires_the_round_the_racks_offer_first(self):
        planner = BotPlanner()
        self._rate(0.0)
        self.manifest[0]['profile']['shells'] = [
            {'index': 0, 'kind': 'armor_piercing', 'penetration': 100.0,
             'damage': 250.0},
            {'index': 1, 'kind': 'armor_piercing_cr', 'penetration': 250.0,
             'damage': 250.0},
        ]
        self.states[0]['ammo_remaining'] = [20, 10]
        contacts = [_contact(2, 0, 150, [11])]
        contacts[0]['armor'] = 200.0
        players = self._report(planner, contacts)

        order = planner.build_orders(
            self.manifest, self.states, players, 1.0)['orders'][0]

        self.assertEqual(0, order['shell_index'])

    def test_a_complete_bot_answers_armour_with_the_round_that_beats_it(self):
        planner = BotPlanner()
        self._rate(1.0)
        self.manifest[0]['profile']['shells'] = [
            {'index': 0, 'kind': 'armor_piercing', 'penetration': 100.0,
             'damage': 250.0},
            {'index': 1, 'kind': 'armor_piercing_cr', 'penetration': 250.0,
             'damage': 250.0},
        ]
        self.states[0]['ammo_remaining'] = [20, 10]
        contacts = [_contact(2, 0, 150, [11])]
        contacts[0]['armor'] = 200.0
        players = self._report(planner, contacts)

        order = planner.build_orders(
            self.manifest, self.states, players, 1.0)['orders'][0]

        self.assertEqual(1, order['shell_index'])

    def test_a_hopeless_bot_presents_its_flat_front(self):
        planner = BotPlanner()
        self._rate(0.0)
        contacts = [_contact(2, 0, 150, [11])]
        players = self._report(planner, contacts)

        order = planner.build_orders(
            self.manifest, self.states, players, 1.0)['orders'][0]

        self.assertEqual('engage', order['combat_mode'])
        self.assertNotIn('hull_angle_degrees', order)

    def test_a_complete_bot_still_angles(self):
        planner = BotPlanner()
        self._rate(1.0)
        contacts = [_contact(2, 0, 150, [11])]
        players = self._report(planner, contacts)

        order = planner.build_orders(
            self.manifest, self.states, players, 1.0)['orders'][0]

        self.assertGreaterEqual(abs(order['hull_angle_degrees']), 12.0)

    def test_target_priority_holds_for_one_lease_not_one_clock_tick(self):
        """A Bot may not change its mind because a timer rolled over."""
        planner = BotPlanner()
        self._rate(0.5)
        contacts = [
            _contact(2, 0, 260, [11]),
            _contact(3, 0, 200, [11]),
        ]
        players = self._report(planner, contacts)
        chosen = []
        for step in range(24):
            now = 1.0 + step * 0.25
            planner.report_contacts(
                contacts, planner.known_targets(self.states, players), now)
            chosen.append(planner.build_orders(
                self.manifest, self.states, players, now)[
                    'orders'][0]['target_id'])

        # The lease may hand the Bot a new target when it expires; it may not
        # hand it a new one because a wall-clock bucket rolled over.
        self.assertLessEqual(len(set(chosen)), 2)
        lease = planner._target_assignments[11]
        first = planner._capable(
            planner._alive_bots(self.manifest, self.states)[0],
            'target_priority', round(lease['until'], 3))
        self.assertEqual(first, planner._capable(
            planner._alive_bots(self.manifest, self.states)[0],
            'target_priority', round(lease['until'], 3)))

    def test_a_latched_capability_ignores_the_occasion(self):
        """A habit may not flip between two ticks of one battle."""
        planner = BotPlanner()
        planner.reset(4)
        bot = {'id': 11, 'team': 1, 'slot': 0, 'rating': 0.5}
        answers = set(
            planner._capable(bot, 'hull_angling', occasion)
            for occasion in range(50))
        self.assertEqual(1, len(answers))

    def test_an_unlatched_capability_is_decided_per_occasion(self):
        planner = BotPlanner()
        planner.reset(4)
        bot = {'id': 11, 'team': 1, 'slot': 0, 'rating': 0.5}
        answers = set(
            planner._capable(bot, 'tactical_cover', occasion)
            for occasion in range(50))
        self.assertEqual(set((True, False)), answers)

    def test_a_new_round_re_rolls_a_latched_habit(self):
        """A slot must not be condemned to one habit for the whole server."""
        answers = set()
        for round_id in range(30):
            planner = BotPlanner()
            planner.reset(round_id)
            answers.add(planner._capable(
                {'id': 11, 'team': 1, 'slot': 0, 'rating': 0.5},
                'hull_angling'))
        self.assertEqual(set((True, False)), answers)

    def test_a_failover_cannot_make_a_bot_change_its_mind(self):
        """Capability is derived, never stored, so a fresh planner agrees."""
        first = BotPlanner()
        first.reset(9)
        second = BotPlanner()
        second.reset(9)
        second.clear_observations()
        bot = {'id': 11, 'team': 1, 'slot': 0, 'rating': 0.5}
        for capability in ('hull_angling', 'tactical_cover', 'flank',
                           'withdraw', 'shell_choice'):
            self.assertEqual(
                first._capable(bot, capability, 'x'),
                second._capable(bot, capability, 'x'), capability)


class ServerBotTargetLadderTests(unittest.TestCase):
    """Which enemy a Bot prefers is a ladder, not one on/off competence.

    Every Bot shoots what its gun can reach and answers a tank in its face.
    Above that, preferring the nearer contact and finishing the most nearly
    dead one arrive with any competence at all, turning on whoever just hit
    you arrives at the regular label boundary, and going for the human player
    instead of a Bot arrives at the veteran label boundary.
    """

    def setUp(self):
        self.route = _route('lane', [
            (0, -100, False), (0, 100, False), (0, 500, False),
        ])
        self.manifest = [_bot(
            11, 1, 0, self.route, 'mediumTank', {'support': 1.0})]
        self.manifest[0]['profile'].update({
            'armor': 120.0,
            'dominant_role': 'support',
            'desired_range': 180.0,
            'fire_range': 520.0,
        })
        self.states = [_state(11, 1, 0, 0)]

    def _rate(self, rating):
        self.manifest[0]['skill_rating'] = rating

    def _report(self, planner, contacts, enemy_bots=()):
        """Report contacts of either kind and return the player roster."""
        players = [
            {'id': raw['target_id'], 'team': 2, 'alive': True}
            for raw in contacts if raw['target_kind'] == 'human'
        ]
        states = list(self.states) + [
            _state(bot_id, 2, 0.0, 0.0) for bot_id in enemy_bots
        ]
        self.states = states
        self.assertEqual(len(contacts), planner.report_contacts(
            contacts, planner.known_targets(states, players), 1.0))
        return players

    def _order(self, planner, players, now=1.0):
        return next(
            order for order in planner.build_orders(
                self.manifest, self.states, players, now)['orders']
            if order['id'] == 11)

    def _target(self, planner, players, now=1.0):
        order = self._order(planner, players, now)
        return order['target_kind'], order['target_id']

    def test_the_ranking_weights_stay_in_their_reviewed_order(self):
        """Each rung must be able to outweigh the rung below it."""
        # The nearest rung has to be able to beat finishing a wreck that is
        # a couple of hundred metres further away, or it is decoration.
        self.assertGreater(
            (NEAREST_TARGET_SCORE_PER_METRE +
             TARGET_REACH_SCORE_PER_METRE) * 220.0,
            TARGET_HEALTH_SCORE_SPAN)
        # Going for the player outweighs finishing a wreck, a tank in your
        # face outweighs going for the player, and answering the tank that
        # just hit you outweighs all of them.
        self.assertLess(TARGET_HEALTH_SCORE_SPAN, HUMAN_TARGET_SCORE_BONUS)
        self.assertLess(HUMAN_TARGET_SCORE_BONUS, CLOSE_THREAT_SCORE_BONUS)
        self.assertLess(CLOSE_THREAT_SCORE_BONUS,
                        RECENT_ATTACKER_SCORE_BONUS)

    def test_a_hopeless_bot_does_not_answer_the_tank_that_hit_it(self):
        planner = BotPlanner()
        self._rate(0.0)
        contacts = [
            _contact(2, 0, 300, [11]),
            _contact(3, 0, 120, [11]),
        ]
        players = self._report(planner, contacts)
        planner.report_damage(11, 'player', 2, 200, 1.0)

        self.assertEqual(('human', 3), self._target(planner, players))

    def test_a_rookie_below_the_retaliation_rung_cannot_reach_it(self):
        """The rung is a real onset, not a low probability."""
        planner = BotPlanner()
        onset = bot_gunnery.capability_onset(
            bot_gunnery.CAPABILITY_TARGET_RETALIATION)
        self._rate(onset - 0.01)
        contacts = [
            _contact(2, 0, 300, [11]),
            _contact(3, 0, 120, [11]),
        ]
        players = self._report(planner, contacts)
        planner.report_damage(11, 'player', 2, 200, 1.0)

        self.assertEqual(('human', 3), self._target(planner, players))

    def test_a_complete_bot_answers_the_tank_that_hit_it(self):
        planner = BotPlanner()
        self._rate(1.0)
        contacts = [
            _contact(2, 0, 300, [11]),
            _contact(3, 0, 120, [11]),
        ]
        players = self._report(planner, contacts)
        planner.report_damage(11, 'player', 2, 200, 1.0)

        self.assertEqual(('human', 2), self._target(planner, players))

    def test_a_bot_below_the_human_rung_shoots_the_nearer_enemy_bot(self):
        planner = BotPlanner()
        self._rate(bot_gunnery.capability_onset(
            bot_gunnery.CAPABILITY_TARGET_HUMAN) - 0.01)
        contacts = [
            _contact(2, 0, 250, [11]),
            _bot_contact(3, 0, 150, [11]),
        ]
        players = self._report(planner, contacts, enemy_bots=(3,))

        self.assertEqual(('bot', 3), self._target(planner, players))

    def test_a_complete_bot_goes_for_the_player(self):
        planner = BotPlanner()
        self._rate(1.0)
        contacts = [
            _contact(2, 0, 250, [11]),
            _bot_contact(3, 0, 150, [11]),
        ]
        players = self._report(planner, contacts, enemy_bots=(3,))

        self.assertEqual(('human', 2), self._target(planner, players))

    def test_a_tank_in_your_face_still_beats_going_for_the_player(self):
        """Self-defence is not a tactic and does not sit on the ladder."""
        planner = BotPlanner()
        self._rate(1.0)
        contacts = [
            _contact(2, 0, 340, [11]),
            _bot_contact(3, 0, 30, [11]),
        ]
        players = self._report(planner, contacts, enemy_bots=(3,))

        self.assertEqual(('bot', 3), self._target(planner, players))

    def test_the_nearest_rung_holds_a_complete_bot_off_a_distant_wreck(self):
        planner = BotPlanner()
        self._rate(1.0)
        contacts = [
            _contact(2, 0, 100, [11]),
            _contact(3, 0, 320, [11]),
        ]
        contacts[1]['health'] = 50
        players = self._report(planner, contacts)

        self.assertEqual(('human', 2), self._target(planner, players))

    def test_a_nearby_wreck_is_still_finished_first(self):
        """The nearest rung must not stop a Bot finishing a kill in reach."""
        planner = BotPlanner()
        self._rate(1.0)
        contacts = [
            _contact(2, 0, 100, [11]),
            _contact(3, 0, 150, [11]),
        ]
        contacts[1]['health'] = 50
        players = self._report(planner, contacts)

        self.assertEqual(('human', 3), self._target(planner, players))

    def test_the_focus_cap_treats_a_player_exactly_like_a_bot(self):
        """Human preference uses the same descriptor-backed focus budget."""
        self.route = _route('lane', [
            (0, -100, False), (0, 100, False), (0, 500, False),
        ])
        bot_ids = list(range(11, 26))
        self.manifest = []
        self.states = []
        for slot, bot_id in enumerate(bot_ids):
            entry = _bot(bot_id, 1, slot, self.route, 'mediumTank',
                         {'support': 1.0})
            entry['profile'].update({
                'armor': 120.0,
                'dominant_role': 'support',
                'desired_range': 180.0,
                'fire_range': 520.0,
            })
            entry['skill_rating'] = 1.0
            self.manifest.append(entry)
            self.states.append(_state(bot_id, 1, float(slot) * 4.0, 0))
        baseline_states = list(self.states)

        # Known damage reserves enough nominal damage plus a spare shot.
        # Low damage can admit the whole roster; only missing descriptors
        # use the fixed count fallback. Neither branch reads target kind.
        for damage, expected in ((None, 2), (250.0, 5), (40.0, 15)):
            with self.subTest(damage=damage):
                for entry in self.manifest:
                    entry['profile']['shells'] = ([] if damage is None else [{
                        'index': 0,
                        'kind': 'ARMOR_PIERCING',
                        'penetration': 200.0,
                        'damage': damage,
                    }])
                counts = {}
                for kind in ('human', 'bot'):
                    planner = BotPlanner()
                    self.states = list(baseline_states)
                    contact = (_contact(2, 0, 150, bot_ids)
                               if kind == 'human' else
                               _bot_contact(2, 0, 150, bot_ids))
                    players = self._report(
                        planner, [contact],
                        enemy_bots=() if kind == 'human' else (2,))
                    for now in (1.0, 1.1):
                        orders = planner.build_orders(
                            self.manifest, self.states, players, now)['orders']
                        counts[kind, now] = sum(
                            1 for order in orders
                            if order['target_id'] == 2 and
                            order['target_kind'] == kind)
                        self.assertEqual(expected, counts[kind, now])
                self.assertEqual(counts['bot', 1.0], counts['human', 1.0])
                self.assertEqual(counts['bot', 1.1], counts['human', 1.1])


class ServerBotArtilleryTests(unittest.TestCase):
    def test_spg_keeps_a_client_proved_target_beyond_direct_fire_range(self):
        planner = BotPlanner()
        route = _route('field', [
            (0, 0, False), (0, 60, False), (0, 1200, False),
        ])
        manifest = [_bot(11, 1, 0, route)]
        states = [_state(11, 1, 0, 60)]
        enemy = {'id': 2, 'team': 2, 'alive': True}
        self.assertEqual(1, planner.report_contacts([{
            'observing_team': 1,
            'target_kind': 'human',
            'target_id': 2,
            'target_team': 2,
            'visible': True,
            'shootable_by_bot_ids': [11],
            'x': 0.0,
            'y': 0.0,
            'z': 1050.0,
            'health': 1000,
            'max_health': 1000,
        }], planner.known_targets(states, [enemy]), 1.0))

        order = planner.build_orders(
            manifest, states, [enemy], 1.0)['orders'][0]

        self.assertEqual(2, order['target_id'])
        self.assertTrue(order['fire_allowed'])
        self.assertEqual('artillery_hold', order['combat_mode'])
        self.assertEqual(1250.0, order['fire_range'])

    def test_mirrored_spgs_choose_stable_rear_non_hold_anchors(self):
        planner = BotPlanner()
        manifest = [
            _bot(11, 1, 0, _route('field', [
                (0, 0, False), (0, 60, False),
                (0, 160, True), (0, 600, False),
            ])),
            _bot(26, 2, 0, _route('field', [
                (0, 600, False), (0, 540, False),
                (0, 440, True), (0, 0, False),
            ])),
        ]
        states = [_state(11, 1, 0, 0), _state(26, 2, 0, 600)]

        deploying = dict((order['id'], order) for order in
                         planner.build_orders(
                             manifest, states, [], 1.0)['orders'])

        self.assertEqual('artillery_deploy', deploying[11]['combat_mode'])
        self.assertEqual('artillery_deploy', deploying[26]['combat_mode'])
        self.assertEqual(1, deploying[11]['route_index'])
        self.assertEqual(1, deploying[26]['route_index'])
        self.assertEqual(60.0, deploying[11]['move_position']['z'])
        self.assertEqual(540.0, deploying[26]['move_position']['z'])
        self.assertEqual(
            600.0,
            deploying[11]['move_position']['z'] +
            deploying[26]['move_position']['z'])
        self.assertFalse(manifest[0]['route']['waypoints'][1]['hold'])
        self.assertFalse(manifest[1]['route']['waypoints'][1]['hold'])

        states[0]['z'] = 60.0
        states[1]['z'] = 540.0
        holding = dict((order['id'], order) for order in
                       planner.build_orders(
                           manifest, states, [], 2.0)['orders'])

        self.assertEqual('artillery_hold', holding[11]['combat_mode'])
        self.assertEqual('artillery_hold', holding[26]['combat_mode'])
        self.assertEqual(0.0, holding[11]['throttle_override'])
        self.assertEqual(0.0, holding[26]['throttle_override'])
        self.assertEqual(deploying[11]['move_position'],
                         holding[11]['move_position'])
        self.assertEqual(deploying[26]['move_position'],
                         holding[26]['move_position'])

    def test_target_does_not_pull_spg_off_anchor(self):
        planner = BotPlanner()
        route = _route('field', [
            (0, 0, False), (0, 60, False),
            (0, 160, False), (0, 600, False),
        ])
        manifest = [_bot(11, 1, 0, route)]
        states = [_state(11, 1, 0, 60)]
        enemy = {'id': 2, 'team': 2, 'alive': True}
        self.assertEqual(1, planner.report_contacts([{
            'observing_team': 1,
            'target_kind': 'human',
            'target_id': 2,
            'target_team': 2,
            'visible': True,
            'shootable_by_bot_ids': [11],
            'x': 0.0,
            'y': 0.0,
            'z': 500.0,
            'health': 1000,
            'max_health': 1000,
        }], planner.known_targets(states, [enemy]), 1.0))

        order = planner.build_orders(
            manifest, states, [enemy], 1.0)['orders'][0]

        self.assertEqual(2, order['target_id'])
        self.assertTrue(order['fire_allowed'])
        self.assertEqual('artillery_hold', order['combat_mode'])
        self.assertEqual({'x': 0.0, 'y': 0.0, 'z': 60.0},
                         order['move_position'])
        self.assertNotIn(order['combat_mode'], (
            'advance_contact', 'take_cover', 'cover_hold',
            'cover_peek', 'cover_return', 'flank'))

    def test_base_defense_preempts_artillery_hold(self):
        planner = BotPlanner()
        manifest = [_bot(11, 1, 0, _route('field', [
            (0, 0, False), (0, 60, False), (0, 600, False),
        ]))]
        states = [_state(11, 1, 0, 60)]
        defense = {
            'bases': {'1': [
                {'id': '1:0', 'x': 0.0, 'y': 0.0, 'z': 0.0},
            ]},
            'states': {'1': {
                'points': 20,
                'time_left': 30.0,
                'invaders': 1,
                'stopped': False,
            }},
            'contributors': {'1': []},
        }

        order = planner.build_orders(
            manifest, states, [], 1.0, defense)['orders'][0]

        self.assertEqual('base_defense', order['combat_mode'])
        self.assertEqual('1:0', order['defense_base_id'])
        self.assertEqual({'x': 0.0, 'y': 0.0, 'z': 0.0},
                         order['move_position'])

    def test_base_defense_releases_one_excess_responder_per_delay(self):
        planner = BotPlanner()
        route = _route('defense-lane', [
            (0, -100, False), (0, 100, False), (0, 500, False),
        ])
        manifest = [
            _bot(11 + index, 1, index, route, 'mediumTank')
            for index in range(4)
        ]
        states = [
            _state(bot['id'], 1, index * 20, 0)
            for index, bot in enumerate(manifest)
        ]
        defense = {
            'bases': {'1': [
                {'id': '1:0', 'x': 0.0, 'y': 0.0, 'z': -100.0},
            ]},
            'states': {'1': {
                'points': 20,
                'time_left': 60.0,
                'invaders': 3,
                'stopped': False,
            }},
            'contributors': {'1': []},
        }

        first = planner.build_orders(
            manifest, states, [], 1.0, defense)['orders']
        first_ids = {order['id'] for order in first
                     if order['combat_mode'] == 'base_defense'}
        self.assertEqual(3, len(first_ids))

        defense['states']['1']['invaders'] = 1
        delayed = planner.build_orders(
            manifest, states, [], 2.0, defense)['orders']
        delayed_ids = {order['id'] for order in delayed
                       if order['combat_mode'] == 'base_defense'}
        self.assertEqual(first_ids, delayed_ids)

        reduced_once = planner.build_orders(
            manifest, states, [], 5.1, defense)['orders']
        reduced_once_ids = {order['id'] for order in reduced_once
                            if order['combat_mode'] == 'base_defense'}
        self.assertEqual(2, len(reduced_once_ids))
        self.assertTrue(reduced_once_ids < first_ids)

        reduced_twice = planner.build_orders(
            manifest, states, [], 8.2, defense)['orders']
        reduced_twice_ids = {order['id'] for order in reduced_twice
                             if order['combat_mode'] == 'base_defense'}
        self.assertEqual(1, len(reduced_twice_ids))
        self.assertTrue(reduced_twice_ids < reduced_once_ids)

    def test_base_defense_keeps_an_arrived_responder_firing_on_capturer(self):
        planner = BotPlanner()
        route = _route('defense-lane', [
            (0, -100, False), (0, 100, False), (0, 500, False),
        ])
        manifest = [
            _bot(11 + index, 1, index, route, 'mediumTank')
            for index in range(3)
        ]
        states = [
            _weapon_state(_state(bot['id'], 1, 0, -100))
            for bot in manifest
        ]
        defense = {
            'bases': {'1': [
                {'id': '1:0', 'x': 0.0, 'y': 0.0, 'z': -100.0},
            ]},
            'states': {'1': {
                'points': 20,
                'time_left': 60.0,
                'invaders': 2,
                'stopped': False,
            }},
            'contributors': {'1': [
                {'kind': 'human', 'id': 2},
            ]},
        }
        initial = planner.build_orders(
            manifest, states, [], 1.0, defense)['orders']
        initial_ids = {order['id'] for order in initial
                       if order['combat_mode'] == 'base_defense'}
        self.assertEqual({11, 12}, initial_ids)

        player = {'id': 2, 'team': 2, 'alive': True}
        contact = _contact(2, 0, -80, [11])
        self.assertEqual(1, planner.report_contacts(
            [contact], planner.known_targets(states, [player]), 2.0))
        defense['states']['1']['invaders'] = 1
        planner.build_orders(manifest, states, [player], 2.0, defense)
        reduced = planner.build_orders(
            manifest, states, [player], 5.1, defense)['orders']
        retained_ids = {order['id'] for order in reduced
                        if order['combat_mode'] == 'base_defense'}

        self.assertEqual({11}, retained_ids)
        retained = next(order for order in reduced if order['id'] == 11)
        self.assertEqual(2, retained['target_id'])
        self.assertTrue(retained['fire_allowed'])

    def test_spg_is_never_a_pressured_route_donor(self):
        planner = BotPlanner()
        route_a = _route('a', [
            (-100, 0, False), (-100, 80, False),
            (-100, 500, False),
        ])
        route_b = _route('b', [
            (100, 0, False), (100, 80, False),
            (100, 500, False),
        ])
        manifest = [
            _bot(11, 1, 0, route_a, 'SPG', {
                'support': 1.0, 'flanker': 1.0, 'scout': 1.0,
            }),
            _bot(12, 1, 1, route_a, 'mediumTank', {
                'support': 0.0, 'flanker': 0.0, 'scout': 0.0,
                'brawler': 1.0,
            }),
            _bot(13, 1, 2, route_b, 'mediumTank', {
                'support': 0.5,
            }),
            _bot(14, 1, 3, route_a, 'mediumTank', {
                'support': 1.0, 'flanker': 1.0,
            }),
        ]
        states = [
            _state(11, 1, -100, 0),
            _state(12, 1, -100, 0),
            _state(13, 1, 100, 0),
            _state(14, 1, -100, 0),
        ]
        enemy = {'id': 2, 'team': 2, 'alive': True}
        self.assertEqual(1, planner.report_contacts([{
            'observing_team': 1,
            'target_kind': 'human',
            'target_id': 2,
            'target_team': 2,
            'visible': True,
            'shootable_by_bot_ids': [],
            'x': 100.0,
            'y': 0.0,
            'z': 250.0,
            'health': 1000,
            'max_health': 1000,
        }], planner.known_targets(states, [enemy]), 1.0))

        orders = dict((order['id'], order) for order in
                      planner.build_orders(
                          manifest, states, [enemy], 1.0)['orders'])

        self.assertEqual('a', orders[11]['route_id'])
        self.assertEqual('b', orders[13]['route_id'])
        self.assertEqual(1, sum(
            orders[bot_id]['route_id'] == 'b' for bot_id in (12, 14)))

    def test_immobile_line_holders_count_but_cannot_be_route_donors(self):
        source = _route('source', [
            (-100, 0, False), (-100, 100, False), (-100, 500, False),
        ])
        target = _route('target', [
            (100, 0, False), (100, 100, False), (100, 500, False),
        ])
        enemy = {'id': 2, 'team': 2, 'alive': True}
        conditions = (
            ('no_pose', {'world_pose': False}, [11], None),
            ('engine', {'critical': {'destroyed': ['engineHealth']}},
             [11], 12),
            ('left_track', {
                'critical': {'destroyed': ['leftTrackHealth']}},
             [11], 12),
            ('right_track', {
                'critical': {'destroyed': ['rightTrackHealth']}},
             [11], 12),
            ('damaged_engine', {'critical': {
                'destroyed': [],
                'devices': [{
                    'name': 'engineHealth', 'state': 'critical',
                }],
            }}, [11], 11),
            ('damaged_track', {'critical': {
                'destroyed': [],
                'devices': [{
                    'name': 'rightTrackHealth', 'state': 'critical',
                }],
            }}, [11], 11),
            ('track_without_lane', {
                'critical': {'destroyed': ['leftTrackHealth']}},
             [], None),
        )

        for unused_name, state_change, observers, donor_id in conditions:
            with self.subTest(condition=unused_name):
                planner = BotPlanner()
                manifest = [
                    _bot(11, 1, 0, source, 'mediumTank', {
                        'support': 1.0, 'flanker': 1.0,
                    }),
                    _bot(12, 1, 1, source, 'heavyTank', {
                        'support': 0.0, 'flanker': 0.0,
                        'brawler': 1.0,
                    }),
                    _bot(13, 1, 2, target, 'mediumTank', {
                        'support': 0.5,
                    }),
                ]
                states = [
                    _weapon_state(_state(11, 1, -100, 0)),
                    _weapon_state(_state(12, 1, -100, 0)),
                    _weapon_state(_state(13, 1, 100, 0)),
                ]
                states[0].update(state_change)
                contact = _contact(2, 100, 250, observers)
                self.assertEqual(1, planner.report_contacts(
                    [contact], planner.known_targets(states, [enemy]), 1.0))

                orders = dict((order['id'], order) for order in
                              planner.build_orders(
                                  manifest, states, [enemy], 1.0)['orders'])

                self.assertEqual(
                    'target' if donor_id == 11 else 'source',
                    orders[11]['route_id'])
                self.assertEqual(
                    'target' if donor_id == 12 else 'source',
                    orders[12]['route_id'])

    def test_rebalance_keeps_scouts_off_an_incompatible_heavy_lane(self):
        planner = BotPlanner()
        middle = _route('middle', [
            (0, 0, False), (0, 100, False), (0, 500, False),
        ], capacity=4,
            class_weights={'lightTank': 1.0, 'heavyTank': 0.02},
            role_weights={'scout': 1.0})
        heavy = _route('heavy', [
            (100, 0, False), (100, 100, False), (100, 500, False),
        ], capacity=6,
            class_weights={'lightTank': 0.12, 'heavyTank': 1.0},
            role_weights={'brawler': 1.0})
        manifest = [
            _bot(20 + value, 1, value, middle, 'lightTank', {'scout': 1.0})
            for value in range(4)
        ] + [
            _bot(30 + value, 1, 4 + value, heavy, 'heavyTank',
                 {'brawler': 1.0})
            for value in range(5)
        ]
        states = [
            _state(bot['id'], 1,
                   0 if bot['profile']['class_tag'] == 'lightTank' else 100,
                   0)
            for bot in manifest
        ]
        bots = planner._alive_bots(manifest, states)
        contacts = [{
            'position': {'x': 100.0, 'y': 0.0, 'z': 250.0},
            'health': 1000.0,
            'max_health': 1000.0,
        } for unused in range(4)]

        planner._rebalance_routes(1, bots, contacts, 1.0)

        self.assertTrue(all(
            planner._route_assignments[bot_id]['route']['id'] == 'middle'
            for bot_id in range(20, 24)))

    def test_spg_does_not_fill_frontline_capacity_during_rebalance(self):
        planner = BotPlanner()
        source = _route('source', [
            (-100, 0, False), (-100, 100, False), (-100, 500, False),
        ], capacity=4)
        target = _route('target', [
            (100, 0, False), (100, 100, False), (100, 500, False),
        ], capacity=1)
        manifest = [
            _bot(41, 1, 0, source, 'mediumTank', {'support': 1.0}),
            _bot(42, 1, 1, source, 'mediumTank', {'support': 0.9}),
            _bot(43, 1, 2, target, 'SPG', {'artillery': 1.0}),
        ]
        states = [
            _state(41, 1, -100, 0),
            _state(42, 1, -100, 0),
            _state(43, 1, 100, 0),
        ]
        bots = planner._alive_bots(manifest, states)
        contacts = [{
            'position': {'x': 100.0, 'y': 0.0, 'z': 250.0},
            'health': 1000.0,
            'max_health': 1000.0,
        }]

        planner._rebalance_routes(1, bots, contacts, 1.0)
        donor_id = next(
            bot_id for bot_id in (41, 42)
            if planner._route_assignments[bot_id]['route']['id'] == 'target')
        donor = next(bot for bot in bots if bot['id'] == donor_id)
        planner._route(donor, 1.1)
        planner._route_states[donor_id]['index'] = 1
        planner._rebalance_routes(1, bots, contacts, 5.0)
        planner._rebalance_routes(1, bots, contacts, 9.0)

        assigned = dict((bot_id, value['route']['id'])
                        for bot_id, value in
                        planner._route_assignments.items())
        self.assertEqual('target', assigned[43])
        self.assertEqual(1, sum(
            assigned[bot_id] == 'target' for bot_id in (41, 42)))
        self.assertEqual(1, planner._route_states[donor_id]['index'])
        self.assertGreater(
            planner._route_assignments[donor_id]['until'], 9.0)


class ServerHumanRamNormalTests(unittest.TestCase):
    @staticmethod
    def _body(player_id, z):
        return {
            'id': player_id, 'vehicle': 'ussr:R11_MS-1',
            'x': 0.0, 'y': 0.0, 'z': float(z), 'yaw': 0.0,
            'pitch': 0.0, 'roll': 0.0,
            'shape': (1.5, 3.5, -0.8, 2.0),
        }

    def test_worker_probe_freezes_first_impact_normal(self):
        state = BattleState()

        request = state._queue_human_ram_probe(
            (1, 2), self._body(1, 0.0), self._body(2, 0.5),
            123000, (0.0, -2.0, 6.5))

        self.assertEqual([0.0, -1.0], request['contact_normal'])
        self.assertEqual([0.0, -1.0],
                         state._human_ram_probe_snapshot()[0][
                             'contact_normal'])

    def test_worker_probe_rejects_a_normal_facing_away_from_first_body(self):
        state = BattleState()

        request = state._queue_human_ram_probe(
            (1, 2), self._body(1, 0.0), self._body(2, 0.5),
            123000, (0.0, 1.0, 6.5))

        self.assertIsNone(request)

    def test_player_receipt_preserves_frozen_first_impact_normal(self):
        state = BattleState()
        state.bot_states[11] = {'id': 11}
        state.bot_state_revision = 1
        state.bot_state_time_us = 123000
        state.human_collision_profiles[1] = {
            'shape': (1.5, 3.5, -0.8, 2.0),
            'ram_profile': {
                'spall_coefficient': 1.0, 'ramming_bonus': 0.0},
        }
        player = Player(
            1, object(), ('127.0.0.1', 1), team=1, slot=0)
        raw = {
            'seq': 1, 'bot_id': 11, 'bot_state_revision': 1,
            'presentation_time_us': 123000,
            'native_contact_time_us': 123000,
            'contact_x': 0.0, 'contact_y': 0.0, 'contact_z': 3.0,
            'contact_normal_x': 0.0, 'contact_normal_z': -1.0,
            'contact_armor_player': 80.0, 'contact_armor_bot': 100.0,
            'contact_spall_player': 1.0, 'contact_bonus_player': 0.0,
            'contact_screened_player': False,
            'contact_screened_bot': False,
            'x': 0.0, 'y': 0.0, 'z': 0.0, 'yaw': 0.0,
            'pitch': 0.0, 'roll': 0.0,
            'vx': 0.0, 'vy': 0.0, 'vz': 10.0,
            'bot_vx': 0.0, 'bot_vy': 0.0, 'bot_vz': 0.0,
        }

        normalized, reason = state._validate_ram_contact(player, raw)

        self.assertIsNone(reason)
        self.assertEqual((0.0, -1.0), (
            normalized['contact_normal_x'],
            normalized['contact_normal_z']))

    def test_player_receipt_allows_one_frame_contact_point_pose_skew(self):
        state = BattleState()
        state.bot_states[11] = {'id': 11}
        state.bot_state_revision = 1
        state.bot_state_time_us = 123000
        state.human_collision_profiles[1] = {
            'shape': (1.5, 3.5, -0.8, 2.0),
            'ram_profile': {
                'spall_coefficient': 1.0, 'ramming_bonus': 0.0},
        }
        player = Player(
            1, object(), ('127.0.0.1', 1), team=1, slot=0)
        raw = {
            'seq': 1, 'bot_id': 11, 'bot_state_revision': 1,
            'presentation_time_us': 123000,
            'native_contact_time_us': 123000,
            'contact_x': 0.0, 'contact_y': 0.0, 'contact_z': 4.0,
            'contact_normal_x': 0.0, 'contact_normal_z': -1.0,
            'contact_armor_player': 80.0, 'contact_armor_bot': 100.0,
            'contact_spall_player': 1.0, 'contact_bonus_player': 0.0,
            'contact_screened_player': False,
            'contact_screened_bot': False,
            'x': 0.0, 'y': 0.0, 'z': 0.0, 'yaw': 0.0,
            'pitch': 0.0, 'roll': 0.0,
            'vx': 0.0, 'vy': 0.0, 'vz': 10.0,
            'bot_vx': 0.0, 'bot_vy': 0.0, 'bot_vz': 0.0,
        }

        normalized, reason = state._validate_ram_contact(player, raw)
        self.assertIsNone(reason)
        self.assertIsNotNone(normalized)

        remote = dict(raw, contact_z=4.5)
        normalized, reason = state._validate_ram_contact(player, remote)
        self.assertIsNone(normalized)
        self.assertEqual('contact_outside_player_body', reason)

    def test_player_receipt_rejects_flipped_or_perpendicular_normal(self):
        state = BattleState()
        state.bot_states[11] = {'id': 11}
        state.bot_state_revision = 1
        state.bot_state_time_us = 123000
        state.human_collision_profiles[1] = {
            'shape': (1.5, 3.5, -0.8, 2.0),
            'ram_profile': {
                'spall_coefficient': 1.0, 'ramming_bonus': 0.0},
        }
        player = Player(
            1, object(), ('127.0.0.1', 1), team=1, slot=0)
        raw = {
            'seq': 1, 'bot_id': 11, 'bot_state_revision': 1,
            'presentation_time_us': 123000,
            'native_contact_time_us': 123000,
            'contact_x': 0.0, 'contact_y': 0.0, 'contact_z': 3.0,
            'contact_normal_x': 0.0, 'contact_normal_z': -1.0,
            'contact_armor_player': 80.0, 'contact_armor_bot': 100.0,
            'contact_spall_player': 1.0, 'contact_bonus_player': 0.0,
            'contact_screened_player': False,
            'contact_screened_bot': False,
            'x': 0.0, 'y': 0.0, 'z': 0.0, 'yaw': 0.0,
            'pitch': 0.0, 'roll': 0.0,
            'vx': 0.0, 'vy': 0.0, 'vz': 10.0,
            'bot_vx': 0.0, 'bot_vy': 0.0, 'bot_vz': 0.0,
        }

        for normal in ((0.0, 1.0), (1.0, 0.0)):
            candidate = dict(
                raw, contact_normal_x=normal[0],
                contact_normal_z=normal[1])
            normalized, reason = state._validate_ram_contact(
                player, candidate)

            self.assertIsNone(normalized)
            self.assertEqual('contact_normal_mismatch', reason)


class BotCombatRoundOneTests(unittest.TestCase):
    def _route(self):
        return {
            'id': 'center',
            'waypoints': [
                {'x': 0.0, 'y': 0.0, 'z': 0.0},
                {'x': 0.0, 'y': 0.0, 'z': 500.0},
            ],
        }

    def test_deflection_feedback_escalates_shells_and_resets_on_pen(self):
        planner = BotPlanner()
        bot = _bot(11, 1, 0, self._route(), 'heavyTank', {'brawler': 1.0})
        bot['profile'].update({
            'desired_range': 72.0,
            'fire_range': 520.0,
            'shells': [
                {'index': 0, 'kind': 'ARMOR_PIERCING',
                 'penetration': 180.0, 'damage': 300.0, 'speed': 900.0},
                {'index': 1, 'kind': 'ARMOR_PIERCING_CR',
                 'penetration': 240.0, 'damage': 300.0, 'speed': 1100.0},
                {'index': 2, 'kind': 'HIGH_EXPLOSIVE',
                 'penetration': 60.0, 'damage': 420.0, 'speed': 700.0},
            ],
        })
        state = _state(11, 1, 0, 0)
        state.update({
            'shell_index': 0, 'ammo_remaining': [30, 20, 10],
            'ammo_reload_pending': False,
        })
        player = {'id': 2, 'team': 2, 'alive': True}
        contact = _contact(2, 0, 200, [11], 'heavyTank')
        contact['armor'] = 100.0
        planner.report_contacts(
            [contact], planner.known_targets([state], [player]), 1.0)
        order = planner.build_orders([bot], [state], [player], 1.0)['orders'][0]
        self.assertEqual(0, order['shell_index'])
        self.assertFalse(order.get('shell_switch_urgent', False))

        planner.report_deflection(11, 'human', 2, 0, 1.5, penetrated=False)
        order = planner.build_orders([bot], [state], [player], 2.0)['orders'][0]
        self.assertEqual(1, order['shell_index'])
        self.assertTrue(order.get('shell_switch_urgent'))

        state['shell_index'] = 1
        planner.report_deflection(11, 'human', 2, 1, 2.5, penetrated=False)
        planner.report_deflection(11, 'human', 2, 1, 3.0, penetrated=False)
        order = planner.build_orders([bot], [state], [player], 3.5)['orders'][0]
        self.assertEqual(2, order['shell_index'])
        self.assertTrue(order.get('shell_switch_urgent'))

        planner.report_deflection(11, 'human', 2, 0, 4.0, penetrated=True)
        state['shell_index'] = 0
        order = planner.build_orders([bot], [state], [player], 4.5)['orders'][0]
        self.assertEqual(0, order['shell_index'])
        self.assertFalse(order.get('shell_switch_urgent', False))

    def test_heavy_tank_engages_visible_target_up_to_raised_fire_range(self):
        planner = BotPlanner()
        bot = _bot(11, 1, 0, self._route(), 'heavyTank', {'brawler': 1.0})
        bot['profile'].update({
            'desired_range': 72.0,
            'fire_range': 520.0,
            'roles': {'brawler': 1.0, 'flanker': 0.0, 'scout': 0.0},
        })
        state = _state(11, 1, 0, 0)
        player = {'id': 2, 'team': 2, 'alive': True}
        contact = _contact(2, 0, 480, [11], 'mediumTank')
        planner.report_contacts(
            [contact], planner.known_targets([state], [player]), 1.0)
        order = planner.build_orders([bot], [state], [player], 1.0)['orders'][0]
        self.assertEqual(2, order['target_id'])
        self.assertTrue(order['fire_allowed'])

    def test_battle_state_reports_bot_deflection_to_planner(self):
        battle = BattleState()
        battle.bot_manifest = [{
            'id': 11, 'team': 1, 'slot': 0, 'name': 'Bot',
            'vehicle': 'ussr:R11_MS-1', 'max_health': 1000,
            'profile': {
                'class_tag': 'mediumTank', 'armor': 80.0,
                'desired_range': 135.0, 'fire_range': 520.0,
                'shells': [],
            },
        }]
        battle.bot_states = {
            11: {
                'id': 11, 'team': 1, 'alive': True,
                'health': 1000, 'max_health': 1000,
            },
        }
        target = Player(2, object(), ('127.0.0.1', 2), team=2, slot=0)
        target.alive = True
        target.health = 1000
        target.max_health = 1000
        battle.players[2] = target
        record = {
            'projectile_id': '1:b:11:1', 'shooter_kind': 'bot',
            'shooter_id': 11, 'team': 1, 'shot_seq': 1, 'shell_index': 0,
            'origin': [0.0, 0.0, 0.0],
        }
        proposal = {
            'target_kind': 'player', 'target_id': 2, 'target': target,
            'target_alive': True, 'target_team': 2,
            'critical': None, 'critical_accepted': False,
            'splash': False, 'high_explosive': False,
            'shot_result': 0, 'damage': 0, 'hull_damage': 0,
            'potential_damage': 300,
            'structural_armor_hit': True, 'stun_end_server_time_ms': 0,
            'pose': [0.0, 0.0, 100.0],
        }
        battle._apply_projectile_effect(record, proposal)
        entry = battle.bot_planner._deflections.get((11, ('human', 2)))
        self.assertEqual(1, entry[0]['count'])


class BotTacticsRoundTwoTests(unittest.TestCase):
    def test_angled_face_point_turns_toward_secondary_visible_threat(self):
        bot = {'id': 11, 'state': {'x': 0.0, 'y': 0.0, 'z': 0.0}}
        personality = {'caution': 0.5}
        target = {'x': 0.0, 'y': 0.0, 'z': 100.0}
        left_flank = [{
            'visible': True,
            'position': {'x': -60.0, 'y': 0.0, 'z': 60.0},
        }]
        right_flank = [{
            'visible': True,
            'position': {'x': 60.0, 'y': 0.0, 'z': 60.0},
        }]
        left_point, left_deg = BotPlanner._angled_face_point(
            bot, target, personality, contacts=left_flank)
        right_point, right_deg = BotPlanner._angled_face_point(
            bot, target, personality, contacts=right_flank)
        self.assertGreater(left_deg, 0.0)
        self.assertLess(left_point['x'], 0.0)
        self.assertLess(right_deg, 0.0)
        self.assertGreater(right_point['x'], 0.0)

    def test_rebalance_routes_moves_two_donors_on_severe_deficit(self):
        planner = BotPlanner()
        west = {
            'id': 'west',
            'waypoints': [
                {'x': -100.0, 'y': 0.0, 'z': 0.0},
                {'x': -100.0, 'y': 0.0, 'z': 200.0},
            ],
        }
        east = {
            'id': 'east',
            'waypoints': [
                {'x': 100.0, 'y': 0.0, 'z': 0.0},
                {'x': 100.0, 'y': 0.0, 'z': 200.0},
            ],
        }
        bots = [
            _bot(11 + i, 1, i, east if i < 4 else west, 'mediumTank')
            for i in range(5)
        ]
        for bot in bots:
            bot['state'] = dict(
                _state(bot['id'], 1, 0, 0), world_pose=True)
        contacts = [
            {
                'id': 20 + i,
                'position': {'x': -100.0, 'y': 0.0, 'z': 120.0 + i * 5.0},
                'health': 1000, 'max_health': 1000,
            }
            for i in range(3)
        ]
        planner._rebalance_routes(1, bots, contacts, 10.0)
        reassigned = [
            bot['id'] for bot in bots
            if planner._route_assignments.get(bot['id'], {}).get(
                'route', {}).get('id') == 'west' and
            planner._route_assignments[bot['id']]['until'] > 0.0
        ]
        self.assertEqual(2, len(reassigned))


class BotAggressionRoundThreeTests(unittest.TestCase):
    def _route(self):
        return {
            'id': 'center',
            'waypoints': [
                {'x': 0.0, 'y': 0.0, 'z': 0.0},
                {'x': 0.0, 'y': 0.0, 'z': 500.0},
            ],
        }

    def test_twenty_percent_hit_keeps_fighting_while_thirty_five_withdraws(self):
        planner = BotPlanner()
        bot = _bot(11, 1, 0, self._route(), 'mediumTank', {'support': 1.0})
        state = _weapon_state(_state(11, 1, 0, 0))
        player = {'id': 2, 'team': 2, 'alive': True}
        contact = _contact(2, 0, 150, [11], 'mediumTank')
        planner.report_contacts(
            [contact], planner.known_targets([state], [player]), 1.0)
        planner.report_damage(11, 'player', 2, 200, 1.1)
        order = planner.build_orders([bot], [state], [player], 1.1)['orders'][0]
        self.assertNotEqual('under_fire_withdraw', order['combat_mode'])
        self.assertTrue(order['fire_allowed'])

        planner.report_damage(11, 'player', 2, 350, 1.2)
        order = planner.build_orders([bot], [state], [player], 1.2)['orders'][0]
        self.assertEqual('under_fire_withdraw', order['combat_mode'])

    def test_healthy_tank_pushes_low_hp_enemy_on_open_ground(self):
        planner = BotPlanner()
        bot = _bot(11, 1, 0, self._route(), 'mediumTank', {'support': 1.0})
        bot['profile'].update({'desired_range': 180.0, 'fire_range': 520.0})
        state = _weapon_state(_state(11, 1, 0, 0))
        state['health'] = 900
        player = {'id': 2, 'team': 2, 'alive': True}
        contact = _contact(2, 0, 120, [11], 'mediumTank')
        contact.update({'health': 250, 'max_health': 1000})
        planner.report_contacts(
            [contact], planner.known_targets([state], [player]), 1.0)
        order = planner.build_orders([bot], [state], [player], 1.0)['orders'][0]
        self.assertEqual('advance_contact', order['combat_mode'])
        # A loaded slow gun takes the settled shot first; it closes at the
        # finishing pace while the next round loads.
        self.assertEqual('fire_halt', order['tactical_phase'])
        self.assertEqual(0.0, order['throttle_override'])
        self.assertTrue(order['fire_allowed'])
        reloading = _weapon_state(
            _state(11, 1, 0, 0), reload_time=12.0, fire_seq=1)
        reloading['health'] = 900
        order = planner.build_orders(
            [bot], [reloading], [player], 1.4)['orders'][0]
        self.assertEqual('advance_contact', order['combat_mode'])
        self.assertGreaterEqual(order['throttle_override'], 0.80)

    def test_nearby_support_pulls_at_most_two_blind_allies(self):
        route = self._route()
        bots = [
            _bot(11 + i, 1, i, route, 'mediumTank')
            for i in range(5)
        ]
        for i, bot in enumerate(bots):
            bot['state'] = dict(
                _weapon_state(_state(bot['id'], 1, i * 10.0, 0.0)),
                world_pose=True)
        contact = {
            'id': 2, 'target_kind': 'human', 'visible': True,
            'position': {'x': 0.0, 'y': 0.0, 'z': 150.0},
            'shootable_by_bot_ids': [11],
        }
        far_contact = {
            'id': 3, 'target_kind': 'human', 'visible': True,
            'position': {'x': 0.0, 'y': 0.0, 'z': 400.0},
            'shootable_by_bot_ids': [11],
        }
        assigned = BotPlanner._assign_nearby_support(
            bots, [contact, far_contact], {11: contact})
        support_ids = [
            bot_id for bot_id, item in assigned.items()
            if item.get('support_advance')
        ]
        self.assertEqual(2, len(support_ids))
        self.assertNotIn(11, support_ids)

    def _support_line(self):
        route = self._route()
        bots = [_bot(11 + i, 1, i, route, 'mediumTank', {'brawler': 0.5})
                for i in range(3)]
        positions = ((0.0, 0.0), (40.0, -30.0), (60.0, -40.0))
        for bot, (x, z) in zip(bots, positions):
            bot['state'] = dict(
                _weapon_state(_state(bot['id'], 1, x, z)), world_pose=True)
        contact = {
            'id': 2, 'target_kind': 'human', 'visible': True,
            'position': {'x': 0.0, 'y': 0.0, 'z': 150.0},
            'shootable_by_bot_ids': [11],
        }
        return bots, contact

    def test_supporters_of_one_shooter_take_separate_places(self):
        bots, contact = self._support_line()
        assigned = BotPlanner._assign_nearby_support(
            bots, [contact], {11: contact})
        first = assigned[12]['support_point']
        second = assigned[13]['support_point']
        # Both approach from the same side; the second is stepped outward
        # instead of being sent onto the first one's place.
        self.assertEqual((16.0, 0.0), (first['x'], first['z']))
        self.assertEqual((28.0, 0.0), (second['x'], second['z']))
        self.assertEqual(
            first, BotPlanner._support_join_point(bots[1], assigned[12]))
        self.assertEqual(
            second, BotPlanner._support_join_point(bots[2], assigned[13]))

    def test_supporter_keeps_off_human_teammate_and_that_players_shot(self):
        bots, contact = self._support_line()
        beside = {'id': 1, 'team': 1, 'alive': True, 'x': 20.0, 'z': 4.0}
        assigned = BotPlanner._assign_nearby_support(
            bots[:2], [contact], {11: contact}, humans=[beside])
        # Both places on the player's side are too close to that player.
        self.assertEqual(
            (-16.0, 0.0),
            (assigned[12]['support_point']['x'],
             assigned[12]['support_point']['z']))

        # A player shooting from behind the line has both near places in
        # the way of the shot; the supporter steps out to a clear one.
        behind = {'id': 1, 'team': 1, 'alive': True, 'x': 16.0, 'z': -60.0}
        assigned = BotPlanner._assign_nearby_support(
            bots[:2], [contact], {11: contact}, humans=[behind])
        point = assigned[12]['support_point']
        self.assertFalse(BotPlanner._support_slot_blocks_human(
            point, contact, [behind]))
        self.assertNotEqual((16.0, 0.0), (point['x'], point['z']))

        crowd = [
            {'id': 1 + i, 'team': 1, 'alive': True, 'x': x, 'z': 0.0}
            for i, x in enumerate((-28.0, -16.0, 16.0, 28.0))]
        assigned = BotPlanner._assign_nearby_support(
            bots[:2], [contact], {11: contact}, humans=crowd)
        self.assertNotIn(12, assigned)

    def _march(self, follower_z, leader_x=0.0, leader_speed=8.0,
               leader_yaw=0.0, follower_speed=8.0):
        route = self._route()
        leader = _bot(11, 1, 0, route, 'heavyTank', {'brawler': 0.5})
        follower = _bot(12, 1, 1, route, 'mediumTank', {'brawler': 0.5})
        leader['state'] = dict(
            _state(11, 1, leader_x, 0.0), speed=leader_speed, yaw=leader_yaw)
        follower['state'] = dict(
            _state(12, 1, 0.0, follower_z), speed=follower_speed, yaw=0.0)
        return leader, follower

    @staticmethod
    def _route_order():
        return {'combat_mode': 'route', 'throttle_override': None}

    def test_marching_bot_eases_off_behind_a_moving_teammate(self):
        planner = BotPlanner()
        leader, follower = self._march(-15.0)
        team = [leader, follower]
        order = self._route_order()
        self.assertTrue(planner._apply_convoy_gap(order, follower, team, ()))
        self.assertEqual(0.55, order['throttle_override'])
        # The vehicle in front is never slowed, so the pair cannot deadlock.
        order = self._route_order()
        self.assertFalse(planner._apply_convoy_gap(order, leader, team, ()))
        self.assertIsNone(order['throttle_override'])

        # The gap is held until it has really opened, then released.
        follower['state']['z'] = -24.0
        order = self._route_order()
        self.assertTrue(planner._apply_convoy_gap(order, follower, team, ()))
        follower['state']['z'] = -30.0
        order = self._route_order()
        self.assertFalse(planner._apply_convoy_gap(order, follower, team, ()))
        follower['state']['z'] = -24.0
        order = self._route_order()
        self.assertFalse(planner._apply_convoy_gap(order, follower, team, ()))

    def test_marching_bot_keeps_full_throttle_when_nobody_leads_it(self):
        cases = (
            dict(follower_z=-15.0, leader_speed=0.0),
            dict(follower_z=-15.0, leader_x=12.0),
            dict(follower_z=-15.0, leader_yaw=3.14159),
            dict(follower_z=-2.0),
            dict(follower_z=-15.0, follower_speed=0.0),
        )
        for case in cases:
            with self.subTest(case=case):
                planner = BotPlanner()
                leader, follower = self._march(**case)
                order = self._route_order()
                self.assertFalse(planner._apply_convoy_gap(
                    order, follower, [leader, follower], ()))
                self.assertIsNone(order['throttle_override'])

        planner = BotPlanner()
        leader, follower = self._march(-15.0)
        for order in ({'combat_mode': 'hold', 'throttle_override': None},
                      {'combat_mode': 'route', 'throttle_override': 0.0}):
            expected = order['throttle_override']
            self.assertFalse(planner._apply_convoy_gap(
                order, follower, [leader, follower], ()))
            self.assertEqual(expected, order['throttle_override'])

    def test_marching_bot_does_not_push_up_behind_a_human_teammate(self):
        planner = BotPlanner()
        unused_leader, follower = self._march(-15.0)
        human = {'id': 1, 'team': 1, 'alive': True,
                 'x': 0.0, 'z': 0.0, 'yaw': 0.0, 'speed': 6.0}
        order = self._route_order()
        self.assertTrue(planner._apply_convoy_gap(
            order, follower, [follower], [human]))
        self.assertEqual(0.55, order['throttle_override'])

    def test_flank_counts_reloading_teammate_as_partner(self):
        route = self._route()
        flanker = _bot(11, 1, 0, route, 'mediumTank', {'flanker': 0.62})
        flanker['state'] = _weapon_state(_state(11, 1, 0, 0))
        partner = _bot(12, 1, 1, route, 'heavyTank', {'brawler': 0.9})
        partner['state'] = _weapon_state(_state(12, 1, 10, 0))
        partner['state'].update({
            'reload_time': 8.0, 'ammo_reload_pending': True,
        })
        contact = {
            'id': 2, 'target_kind': 'human', 'visible': True,
            'position': {'x': 0.0, 'y': 0.0, 'z': 180.0},
            'shootable_by_bot_ids': [11, 12],
            'assigned_shooter_ids': [11, 12],
            'flank_suppressor_bot_ids': [12],
        }
        self.assertTrue(BotPlanner._should_flank(
            flanker, contact, [flanker, partner]))


class BotSituationalRoundFourTests(unittest.TestCase):
    def _route(self):
        return {
            'id': 'center',
            'waypoints': [
                {'x': 0.0, 'y': 0.0, 'z': 0.0},
                {'x': 0.0, 'y': 0.0, 'z': 500.0},
            ],
        }

    def _line_bot(self, bot_id, slot=0, class_tag='mediumTank',
                  dominant='support'):
        bot = _bot(bot_id, 1, slot, self._route(), class_tag,
                   {'support': 1.0})
        bot['profile'].update({
            'desired_range': 180.0, 'fire_range': 520.0,
            'dominant_role': dominant, 'armor': 60.0})
        return bot

    def _far_mode(self, bot, states, contacts, players, enemy_states=()):
        planner = BotPlanner()
        all_states = list(states) + list(enemy_states)
        planner.report_contacts(
            contacts, planner.known_targets(all_states, players), 1.0)
        orders = planner.build_orders(
            [bot], all_states, players, 1.0)['orders']
        return next(order for order in orders if order['id'] == bot['id'])

    def test_battle_momentum_reads_only_the_alive_scoreboard(self):
        known = BotPlanner.known_targets(
            [_state(11, 1, 0, 0), _state(12, 1, 0, 0),
             dict(_state(21, 2, 0, 0), alive=False)],
            [{'id': 2, 'team': 2, 'alive': True}])
        self.assertEqual(0.5, BotPlanner._battle_momentum(1, known))
        self.assertEqual(-0.5, BotPlanner._battle_momentum(2, known))
        self.assertEqual(0.0, BotPlanner._battle_momentum(1, {}))

    def test_local_edge_counts_grouped_enemies_and_proved_allies(self):
        bot = {'id': 11, 'state': _weapon_state(_state(11, 1, 0, 0)),
               'profile': {}}
        ally = {'id': 12, 'state': _weapon_state(_state(12, 1, 30, 0)),
                'profile': {}}
        distant = {'id': 13, 'state': _weapon_state(_state(13, 1, 900, 0)),
                   'profile': {}}

        def contact(target_id, x, z, visible=True, threatened=()):
            return {
                'id': target_id, 'target_kind': 'human', 'visible': visible,
                'position': {'x': float(x), 'y': 0.0, 'z': float(z)},
                'health': 1000, 'max_health': 1000,
                'shootable_by_bot_ids': [11],
                'threatened_bot_ids': list(threatened),
            }

        focus = contact(2, 0, 300)
        self.assertEqual(0.0, BotPlanner._local_edge(
            bot, focus, [focus], [bot]))
        self.assertEqual(0.5, BotPlanner._local_edge(
            bot, focus, [focus], [bot, ally, distant]))
        second = contact(3, 40, 320)
        self.assertEqual(-0.5, BotPlanner._local_edge(
            bot, focus, [focus, second], [bot]))
        # A far contact matters only with positive incoming-lane evidence.
        far = contact(4, 600, 300)
        self.assertEqual(0.0, BotPlanner._local_edge(
            bot, focus, [focus, far], [bot]))
        self.assertEqual(-0.5, BotPlanner._local_edge(
            bot, focus, [focus, contact(4, 600, 300, threatened=[11])],
            [bot]))
        # A remembered but unseen contact counts for half.
        self.assertEqual(-0.333, BotPlanner._local_edge(
            bot, focus, [focus, contact(3, 40, 320, visible=False)], [bot]))

    def test_outnumbered_line_tank_holds_and_keeps_shooting(self):
        # Bot 14 is a bold temperament: alone against one enemy it closes.
        bot = self._line_bot(14)
        state = _weapon_state(_state(14, 1, 0, 0), reload_time=10.0)
        # An even scoreboard: this Bot and one human against two enemies.
        players = [{'id': 2, 'team': 2, 'alive': True},
                   {'id': 3, 'team': 2, 'alive': True},
                   {'id': 4, 'team': 1, 'alive': True}]
        even = self._far_mode(
            bot, [state], [_contact(2, 0, 400, [14])], players)
        self.assertEqual('advance_contact', even['combat_mode'])
        outnumbered = self._far_mode(
            bot, [state],
            [_contact(2, 0, 400, [14]), _contact(3, 30, 410, [14])],
            players)
        self.assertEqual('support_hold', outnumbered['combat_mode'])
        self.assertEqual(0.0, outnumbered['throttle_override'])
        self.assertEqual(2, outnumbered['target_id'])

    def test_standoff_gun_holds_range_until_the_fight_is_won(self):
        players = [{'id': 2, 'team': 2, 'alive': True},
                   {'id': 3, 'team': 2, 'alive': True},
                   {'id': 4, 'team': 1, 'alive': True}]
        state = _weapon_state(_state(14, 1, 0, 0), reload_time=10.0)
        contact = _contact(2, 0, 400, [14])
        line = self._far_mode(self._line_bot(14), [state], [contact], players)
        self.assertEqual('advance_contact', line['combat_mode'])
        sniper = self._line_bot(14, class_tag='AT-SPG', dominant='sniper')
        held = self._far_mode(sniper, [state], [contact], players)
        self.assertEqual('support_hold', held['combat_mode'])
        assault = self._line_bot(14, class_tag='AT-SPG', dominant='sniper')
        assault['profile']['armor'] = 200.0
        self.assertEqual('advance_contact', self._far_mode(
            assault, [state], [contact], players)['combat_mode'])
        # A scoreboard lead tips the same standoff gun into the advance.
        winning = players + [
            {'id': 5 + index, 'team': 1, 'alive': True}
            for index in range(6)]
        self.assertEqual('advance_contact', self._far_mode(
            sniper, [state], [contact], winning)['combat_mode'])

    def test_winning_team_presses_and_losing_team_preserves_low_health(self):
        bot = self._line_bot(14)
        personality = BotPlanner._personality(14)
        neutral_line = 0.12 + personality['caution'] * 0.10
        contact = _contact(2, 0, 400, [14])

        def mode(health_fraction, players):
            state = _weapon_state(_state(14, 1, 0, 0))
            state['health'] = int(round(1000 * health_fraction))
            return self._far_mode(bot, [state], [contact], players)[
                'combat_mode']

        even = [{'id': 2, 'team': 2, 'alive': True}]
        losing = even + [{'id': 3 + index, 'team': 2, 'alive': True}
                         for index in range(4)]
        winning = even + [{'id': 3 + index, 'team': 1, 'alive': True}
                          for index in range(4)]
        self.assertEqual('low_health_retreat', mode(neutral_line - 0.01, even))
        self.assertNotEqual(
            'low_health_retreat', mode(neutral_line + 0.02, even))
        self.assertEqual(
            'low_health_retreat', mode(neutral_line + 0.02, losing))
        self.assertNotEqual(
            'low_health_retreat', mode(neutral_line - 0.01, winning))

    def test_far_mode_is_reassessed_after_a_settled_dwell(self):
        planner = BotPlanner()
        bot = {'id': 14}
        focus = {'target_kind': 'human', 'id': 2}
        self.assertEqual('advance_contact', planner._stable_range_mode(
            bot, focus, 400.0, 200.0, 'advance_contact', 520.0, 1.0))
        self.assertEqual('advance_contact', planner._stable_range_mode(
            bot, focus, 400.0, 200.0, 'support_hold', 520.0, 3.0))
        self.assertEqual('support_hold', planner._stable_range_mode(
            bot, focus, 400.0, 200.0, 'support_hold', 520.0, 5.5))
        # Beyond the gun's reach a hold is never an option.
        self.assertEqual('advance_contact', planner._stable_range_mode(
            bot, focus, 600.0, 200.0, 'support_hold', 520.0, 12.0))

    def _advancing_order(self, planner, bot, state, now):
        players = [{'id': 2, 'team': 2, 'alive': True}]
        planner.report_contacts(
            [_contact(2, 0, 400, [14])],
            planner.known_targets([state], players), now)
        return planner.build_orders([bot], [state], players, now)['orders'][0]

    def test_slow_gun_halts_for_the_end_of_its_reload_then_moves(self):
        planner = BotPlanner()
        bot = self._line_bot(14)
        reloading = _weapon_state(_state(14, 1, 0, 0), reload_time=10.0)
        order = self._advancing_order(planner, bot, reloading, 1.0)
        self.assertEqual('advance_contact', order['combat_mode'])
        self.assertEqual(0.72, order['throttle_override'])
        self.assertNotIn('tactical_phase', order)

        settling = _weapon_state(_state(14, 1, 0, 0), reload_time=1.5)
        order = self._advancing_order(planner, bot, settling, 2.0)
        self.assertEqual('advance_contact', order['combat_mode'])
        self.assertEqual(0.0, order['throttle_override'])
        self.assertEqual('fire_halt', order['tactical_phase'])
        self.assertFalse(order['fire_allowed'])

        ready = _weapon_state(_state(14, 1, 0, 0))
        order = self._advancing_order(planner, bot, ready, 3.0)
        self.assertEqual(0.0, order['throttle_override'])
        self.assertTrue(order['fire_allowed'])

        fired = _weapon_state(
            _state(14, 1, 0, 0), reload_time=20.0, fire_seq=1)
        order = self._advancing_order(planner, bot, fired, 3.4)
        self.assertEqual(0.72, order['throttle_override'])

    def test_fire_halt_expires_when_no_shot_leaves(self):
        planner = BotPlanner()
        bot = self._line_bot(14)
        ready = _weapon_state(_state(14, 1, 0, 0))
        self.assertEqual(0.0, self._advancing_order(
            planner, bot, ready, 1.0)['throttle_override'])
        self.assertEqual(0.0, self._advancing_order(
            planner, bot, ready, 4.5)['throttle_override'])
        # The round never left: resume, and do not halt again at once.
        self.assertEqual(0.72, self._advancing_order(
            planner, bot, ready, 5.1)['throttle_override'])
        self.assertEqual(0.72, self._advancing_order(
            planner, bot, ready, 8.0)['throttle_override'])
        self.assertEqual(0.0, self._advancing_order(
            planner, bot, ready, 11.5)['throttle_override'])

    def test_fast_gun_keeps_moving_and_magazine_unloads_from_a_halt(self):
        planner = BotPlanner()
        bot = self._line_bot(14)
        fast = _weapon_state(_state(14, 1, 0, 0))
        fast['reload_duration'] = 3.0
        self.assertEqual(0.72, self._advancing_order(
            planner, bot, fast, 1.0)['throttle_override'])

        planner = BotPlanner()
        magazine = _weapon_state(
            _state(14, 1, 0, 0), clip=3, clip_size=4, reload_time=2.5)
        magazine['reload_duration'] = 2.5
        self.assertEqual(0.0, self._advancing_order(
            planner, bot, magazine, 1.0)['throttle_override'])
        empty = _weapon_state(
            _state(14, 1, 0, 0), clip=0, clip_size=4, reload_time=25.0,
            reload_pending=True, fire_seq=3)
        self.assertEqual(0.72, self._advancing_order(
            planner, bot, empty, 2.0)['throttle_override'])

    def test_finishing_push_closes_during_reload_and_avoids_a_trap(self):
        planner = BotPlanner()
        bot = self._line_bot(14)
        players = [{'id': 2, 'team': 2, 'alive': True},
                   {'id': 3, 'team': 2, 'alive': True},
                   {'id': 4, 'team': 1, 'alive': True}]
        cripple = _contact(2, 0, 120, [14])
        cripple.update({'health': 250, 'max_health': 1000})
        state = _weapon_state(_state(14, 1, 0, 0), reload_time=10.0)
        planner.report_contacts(
            [cripple], planner.known_targets([state], players), 1.0)
        order = planner.build_orders([bot], [state], players, 1.0)['orders'][0]
        self.assertEqual('advance_contact', order['combat_mode'])
        self.assertEqual(0.85, order['throttle_override'])

        trapped = BotPlanner()
        trapped.report_contacts(
            [cripple, _contact(3, 20, 150, [14])],
            trapped.known_targets([state], players), 1.0)
        order = trapped.build_orders([bot], [state], players, 1.0)['orders'][0]
        self.assertNotEqual(0.85, order['throttle_override'])

    def _ranking_bot(self, bot_id=11):
        bot = self._line_bot(bot_id)
        bot['rating'] = 1.0
        bot['profile']['shells'] = [
            {'index': 0, 'kind': 'ARMOR_PIERCING', 'penetration': 200.0,
             'damage': 400.0}]
        return bot

    def test_target_ranking_prefers_the_contact_one_round_finishes(self):
        planner = BotPlanner()
        bot = self._ranking_bot()
        state = _weapon_state(_state(11, 1, 0, 0))
        players = [{'id': 2, 'team': 2, 'alive': True},
                   {'id': 3, 'team': 2, 'alive': True}]
        near = _contact(2, 0, 150, [11])
        near.update({'health': 700, 'max_health': 1000})
        killable = _contact(3, 0, 380, [11])
        killable.update({'health': 300, 'max_health': 1600})
        planner.report_contacts(
            [near, killable], planner.known_targets([state], players), 1.0)
        order = planner.build_orders([bot], [state], players, 1.0)['orders'][0]
        self.assertEqual(3, order['target_id'])

        control = BotPlanner()
        killable['health'] = 400
        control.report_contacts(
            [near, killable], control.known_targets([state], players), 1.0)
        order = control.build_orders([bot], [state], players, 1.0)['orders'][0]
        self.assertEqual(2, order['target_id'])

    def test_target_ranking_leaves_a_contact_that_keeps_bouncing(self):
        bot = self._ranking_bot()
        state = _weapon_state(_state(11, 1, 0, 0))
        players = [{'id': 2, 'team': 2, 'alive': True},
                   {'id': 3, 'team': 2, 'alive': True}]
        contacts = [_contact(2, 0, 150, [11]), _contact(3, 60, 250, [11])]

        def target(bounces):
            planner = BotPlanner()
            planner.report_contacts(
                contacts, planner.known_targets([state], players), 1.0)
            for index in range(bounces):
                planner.report_deflection(
                    11, 'player', 2, 0, 1.0 + index * 0.1)
            return planner.build_orders(
                [bot], [state], players, 1.5)['orders'][0]['target_id']

        self.assertEqual(2, target(0))
        self.assertEqual(2, target(1))
        self.assertEqual(3, target(2))

    def test_target_ranking_answers_the_contact_with_an_incoming_lane(self):
        bot = self._ranking_bot()
        state = _weapon_state(_state(11, 1, 0, 0))
        players = [{'id': 2, 'team': 2, 'alive': True},
                   {'id': 3, 'team': 2, 'alive': True}]

        def target(threatened):
            planner = BotPlanner()
            aimed = _contact(3, 60, 250, [11])
            aimed['threatened_bot_ids'] = list(threatened)
            planner.report_contacts(
                [_contact(2, 0, 150, [11]), aimed],
                planner.known_targets([state], players), 1.0)
            return planner.build_orders(
                [bot], [state], players, 1.0)['orders'][0]['target_id']

        self.assertEqual(2, target([]))
        self.assertEqual(3, target([11]))

    def _support_case(self, supporter_health=1000, extra_contacts=()):
        planner = BotPlanner()
        manifest = [self._line_bot(11, 0), self._line_bot(12, 1)]
        shooter = _weapon_state(_state(11, 1, 0, 0))
        supporter = _weapon_state(_state(12, 1, 60, -40))
        supporter['health'] = supporter_health
        players = [{'id': 2 + index, 'team': 2, 'alive': True}
                   for index in range(4)]
        states = [shooter, supporter]
        planner.report_contacts(
            [_contact(2, 0, 150, [11])] + list(extra_contacts),
            planner.known_targets(states, players), 1.0)
        orders = dict((order['id'], order) for order in planner.build_orders(
            manifest, states, players, 1.0)['orders'])
        return orders

    def test_blind_supporter_joins_the_proved_firing_line(self):
        orders = self._support_case()
        order = orders[12]
        self.assertEqual('support_join', order['combat_mode'])
        self.assertIsNone(order['target_id'])
        self.assertFalse(order['fire_allowed'])
        self.assertEqual(0.85, order['throttle_override'])
        # Beside the shooter on the supporter's own side, never at the enemy.
        self.assertEqual({'x': 16.0, 'y': 0.0, 'z': 0.0},
                         order['move_position'])
        self.assertEqual({'x': 0.0, 'y': 0.0, 'z': 150.0},
                         order['aim_position'])
        self.assertEqual(2, orders[11]['target_id'])

    def test_supporter_holds_once_it_reaches_the_firing_line(self):
        planner = BotPlanner()
        manifest = [self._line_bot(11, 0), self._line_bot(12, 1)]
        states = [_weapon_state(_state(11, 1, 0, 0)),
                  _weapon_state(_state(12, 1, 20, -4))]
        players = [{'id': 2, 'team': 2, 'alive': True}]
        planner.report_contacts(
            [_contact(2, 0, 150, [11])],
            planner.known_targets(states, players), 1.0)
        order = next(
            order for order in planner.build_orders(
                manifest, states, players, 1.0)['orders']
            if order['id'] == 12)
        self.assertEqual('support_join', order['combat_mode'])
        self.assertEqual(0.0, order['throttle_override'])
        self.assertEqual({'x': 20.0, 'y': 0.0, 'z': -4.0},
                         order['move_position'])

    def test_supporter_without_a_lane_does_not_park_on_the_line(self):
        planner = BotPlanner()
        manifest = [self._line_bot(11, 0), self._line_bot(12, 1)]
        states = [_weapon_state(_state(11, 1, 0, 0)),
                  _weapon_state(_state(12, 1, 20, -4))]
        players = [{'id': 2, 'team': 2, 'alive': True}]

        def mode(now):
            planner.report_contacts(
                [_contact(2, 0, 150, [11])],
                planner.known_targets(states, players), now)
            return next(
                order for order in planner.build_orders(
                    manifest, states, players, now)['orders']
                if order['id'] == 12)['combat_mode']

        self.assertEqual('support_join', mode(1.0))
        self.assertEqual('support_join', mode(4.5))
        self.assertEqual('route', mode(5.1))
        self.assertEqual('route', mode(12.0))
        self.assertEqual('support_join', mode(15.5))

    def _support_orders(self, planner, states, now):
        manifest = [self._line_bot(11, 0), self._line_bot(12, 1)]
        players = [{'id': 2, 'team': 2, 'alive': True}]
        planner.report_contacts(
            [_contact(2, 0, 150, [11])],
            planner.known_targets(states, players), now)
        return next(
            order for order in planner.build_orders(
                manifest, states, players, now)['orders']
            if order['id'] == 12)

    def test_supporter_is_not_sent_to_a_distant_shooter(self):
        # Within reach of the contact, but the only shooter is far away.
        states = [_weapon_state(_state(11, 1, -120, 0)),
                  _weapon_state(_state(12, 1, 60, 40))]
        order = self._support_orders(BotPlanner(), states, 1.0)
        self.assertEqual('route', order['combat_mode'])

    def test_supporter_keeps_its_place_while_the_shooter_shifts(self):
        planner = BotPlanner()
        shooter = _weapon_state(_state(11, 1, 0, 0))
        states = [shooter, _weapon_state(_state(12, 1, 60, -40))]
        first = self._support_orders(planner, states, 1.0)
        shooter['x'] = 10.0
        second = self._support_orders(planner, states, 1.4)
        self.assertEqual('support_join', second['combat_mode'])
        self.assertEqual(first['move_position'], second['move_position'])
        shooter['x'] = 40.0
        shooter['z'] = 30.0
        third = self._support_orders(planner, states, 1.8)
        self.assertEqual('support_join', third['combat_mode'])
        self.assertNotEqual(first['move_position'], third['move_position'])

    def test_supporter_gives_up_a_join_it_cannot_reach(self):
        planner = BotPlanner()
        states = [_weapon_state(_state(11, 1, 0, 0)),
                  _weapon_state(_state(12, 1, 60, -40))]

        def mode(now):
            return self._support_orders(planner, states, now)['combat_mode']

        self.assertEqual('support_join', mode(1.0))
        self.assertEqual('support_join', mode(20.5))
        self.assertEqual('route', mode(21.1))
        self.assertEqual('route', mode(30.0))
        self.assertEqual('support_join', mode(31.5))

    def test_damaged_or_outnumbered_supporter_stays_on_its_route(self):
        damaged = self._support_case(supporter_health=400)[12]
        self.assertEqual('route', damaged['combat_mode'])
        self.assertIsNone(damaged['target_id'])
        outnumbered = self._support_case(extra_contacts=[
            _contact(3, 30, 160, []), _contact(4, -30, 170, []),
            _contact(5, 0, 190, [])])[12]
        self.assertEqual('route', outnumbered['combat_mode'])
        self.assertFalse(outnumbered['fire_allowed'])

    def _holding_map(self):
        left = _route('left', [
            (0, 0, False), (-100, 100, False), (0, 500, False),
        ], capacity=2, role_weights={'brawler': 1.0})
        right = _route('right', [
            (0, 0, False), (100, 100, False), (0, 500, False),
        ], capacity=2, role_weights={'scout': 1.0})
        rear = _route('rear', [
            (0, 0, False), (-40, -15, False), (-80, -30, True),
        ], capacity=2, role_weights={'artillery': 1.0})
        enemy = _route('enemy', [
            (0, 500, False), (0, 250, False), (0, 0, False),
        ], capacity=6)
        return left, right, rear, enemy

    @staticmethod
    def _route_ids(planner, manifest, now=1.0, dead=()):
        states = [dict(_state(bot['id'], bot['team'], 0,
                              0 if bot['team'] == 1 else 500),
                       alive=bot['id'] not in dead)
                  for bot in manifest]
        orders = planner.build_orders(manifest, states, [], now)['orders']
        return dict((order['id'], order['route_id']) for order in orders)

    def test_vehicle_that_cannot_hold_leaves_the_rear_route(self):
        left, right, rear, enemy = self._holding_map()
        manifest = [
            _bot(11, 1, 0, left, 'heavyTank', {'brawler': 1.0}),
            _bot(12, 1, 1, left, 'heavyTank', {'brawler': 1.0}),
            _bot(13, 1, 2, right, 'mediumTank', {'support': 1.0}),
            _bot(14, 1, 3, rear, 'lightTank', {'scout': 1.0}),
            _bot(15, 1, 4, rear, 'AT-SPG', {'sniper': 1.0}),
            _bot(16, 1, 5, rear, 'SPG', {'artillery': 1.0}),
            _bot(21, 2, 0, enemy, 'heavyTank', {'brawler': 1.0}),
        ]
        planner = BotPlanner()
        routes = self._route_ids(planner, manifest)
        # The light tank joins the emptier fighting route; the tank destroyer
        # and the SPG can fight from the rear and stay.
        self.assertEqual('right', routes[14])
        self.assertEqual('rear', routes[15])
        self.assertEqual('rear', routes[16])
        self.assertEqual('left', routes[11])
        self.assertEqual('rear', manifest[3]['route']['id'])

        # The move outlives every original member of the route it joined.
        routes = self._route_ids(planner, manifest, 2.0, dead=(13,))
        self.assertEqual('right', routes[14])
        self.assertNotIn(13, routes)

    def test_misplaced_vehicles_spread_over_the_fighting_routes(self):
        left, right, rear, enemy = self._holding_map()
        manifest = [
            _bot(11, 1, 0, left, 'heavyTank', {'brawler': 1.0}),
            _bot(13, 1, 1, right, 'mediumTank', {'support': 1.0}),
            _bot(14, 1, 2, rear, 'mediumTank', {'brawler': 1.0}),
            _bot(15, 1, 3, rear, 'lightTank', {'scout': 1.0}),
            _bot(21, 2, 0, enemy, 'heavyTank', {'brawler': 1.0}),
        ]
        routes = self._route_ids(BotPlanner(), manifest)
        # Equal crowding is settled by the role the route was authored for.
        self.assertEqual('left', routes[14])
        self.assertEqual('right', routes[15])

    def test_through_routes_are_never_treated_as_holding(self):
        left, right, unused_rear, enemy = self._holding_map()
        manifest = [
            _bot(11, 1, 0, left, 'lightTank', {'scout': 1.0}),
            _bot(13, 1, 1, right, 'lightTank', {'scout': 1.0}),
            _bot(21, 2, 0, enemy, 'lightTank', {'scout': 1.0}),
        ]
        planner = BotPlanner()
        routes = self._route_ids(planner, manifest)
        self.assertEqual({11: 'left', 13: 'right', 21: 'enemy'}, routes)
        self.assertEqual({}, planner._route_redeployments)

    def _standing_bot(self, planner, seconds, order, x=0.0, moving=False):
        planner._last_orders = {'orders': [dict(order, id=11)]}
        steps = int(seconds * 3)
        for step in range(steps + 1):
            position = x + (step * 3.0 if moving else 0.0)
            planner._activity_frame = ((11, position, 0.0),)
            planner.record_activity(100.0 + step / 3.0)
        return planner.activity_summary()[11]

    def test_activity_separates_stuck_parked_fighting_and_driving(self):
        far = {'x': 0.0, 'y': 0.0, 'z': 200.0}
        here = {'x': 0.0, 'y': 0.0, 'z': 2.0}
        cases = (
            ('stuck', dict(combat_mode='route', target_id=None,
                           move_position=far), False),
            ('parked', dict(combat_mode='route', target_id=None,
                            move_position=here), False),
            ('fighting', dict(combat_mode='engage', target_id=2,
                              move_position=far), False),
            ('driving', dict(combat_mode='route', target_id=None,
                             move_position=far), True),
        )
        for name, order, moving in cases:
            with self.subTest(name=name):
                row = self._standing_bot(BotPlanner(), 30.0, order,
                                         moving=moving)
                self.assertAlmostEqual(30.0, row['lived'], delta=0.5)
                for kind in ('stuck', 'parked'):
                    if kind == name:
                        # The first seconds of a stop are not counted.
                        self.assertAlmostEqual(27.0, row[kind], delta=0.7)
                        self.assertEqual(kind, row['longest_kind'])
                        self.assertEqual('route', row['longest_mode'])
                        self.assertAlmostEqual(row[kind], row['longest'])
                    else:
                        self.assertEqual(0.0, row[kind])

    def test_activity_survives_death_and_a_late_pass_is_not_overcounted(self):
        planner = BotPlanner()
        order = dict(combat_mode='route', target_id=None,
                     move_position={'x': 0.0, 'y': 0.0, 'z': 200.0})
        planner._last_orders = {'orders': [dict(order, id=11)]}
        planner._activity_frame = ((11, 0.0, 0.0),)
        planner.record_activity(10.0)
        planner.record_activity(70.0)
        self.assertEqual(1.0, planner.activity_summary()[11]['lived'])
        # A dead bot leaves the frame but keeps its record until the reset.
        planner._activity_frame = ()
        planner.record_activity(71.0)
        self.assertIn(11, planner.activity_summary())
        planner.reset(2)
        self.assertEqual({}, planner.activity_summary())

    def test_live_planner_pass_records_activity_only_when_asked(self):
        route = self._route()
        manifest = [_bot(11, 1, 0, route, 'mediumTank', {'support': 1.0})]
        states = [_state(11, 1, 0, 0)]
        planner = BotPlanner()
        planner.build_orders(manifest, states, [], 1.0)
        self.assertEqual({}, planner.activity_summary())
        planner.build_orders(manifest, states, [], 2.0, live=True)
        self.assertIn(11, planner.activity_summary())

    def test_finished_battle_logs_one_report_line_per_bot(self):
        import lan_battle_server as server_module
        from unittest import mock
        state = BattleState(map_name='01_karelia')
        state.client_build = CLIENT_BUILD_0922
        state.round_id = 3
        route = self._route()
        manifest = [_bot(11, 1, 0, route, 'mediumTank', {'support': 1.0}),
                    _bot(12, 2, 0, route, 'lightTank', {'scout': 1.0})]
        for entry, vehicle in zip(manifest, ('ussr:R23_T-43',
                                             'germany:G113_SP_I_C')):
            entry['vehicle'] = vehicle
            entry['name'] = 'bot'
        state.bot_manifest = manifest
        state.bot_states = {11: _state(11, 1, 0, 0),
                            12: dict(_state(12, 2, 0, 500), alive=False,
                                     health=0)}
        row = state._statistics_row('bot', 11)
        row['damage_dealt'] = 900
        row['kills'] = 1
        state.bot_planner._activity = {12: {
            'lived': 200.0, 'stuck': 4.0, 'parked': 180.0, 'longest': 180.0,
            'longest_kind': 'parked', 'longest_mode': 'route',
            'longest_x': 46.0, 'longest_z': 270.0}}
        with mock.patch.object(server_module, '_server_log') as log:
            self.assertTrue(state._finish_battle(
                1, 'team_eliminated', record_receipts=False))
        lines = [call.args[0] for call in log.call_args_list
                 if call.args[0].startswith('BOT REPORT')]
        self.assertEqual(2, len(lines))
        self.assertIn('round=3 id=11 team=1 vehicle=ussr:R23_T-43 '
                      'class=mediumTank alive=True damage=900 kills=1',
                      lines[0])
        self.assertIn('id=12 team=2', lines[1])
        self.assertIn('alive=False', lines[1])
        self.assertIn('lived=200 stuck=4 parked=180 longest=180 '
                      'longest_kind=parked longest_mode=route '
                      'longest_at=(46,270)', lines[1])

        # A broken report must never keep the result from being announced.
        state = BattleState(map_name='01_karelia')
        state.bot_manifest = manifest
        state.bot_planner.activity_summary = mock.Mock(
            side_effect=RuntimeError('boom'))
        with mock.patch.object(server_module, '_server_log') as log:
            self.assertTrue(state._finish_battle(
                1, 'team_eliminated', record_receipts=False))
        self.assertIsNotNone(state.battle_result)
        self.assertTrue(any('BOT REPORT failed' in call.args[0]
                            for call in log.call_args_list))


if __name__ == '__main__':
    unittest.main()
