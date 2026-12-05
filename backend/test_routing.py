import random
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import networkx as nx

import main
import storage

# Keep tests away from the real near-miss database.
_TEST_DATA = tempfile.TemporaryDirectory()
main.NEAR_MISSES = main.NearMissStore(Path(_TEST_DATA.name) / "near_misses.sqlite3")


def sample_graph() -> nx.Graph:
    graph = nx.Graph()
    points = {
        1: (43.4400, -79.6700),
        2: (43.4410, -79.6700),
        3: (43.4400, -79.6710),
        4: (43.4410, -79.6710),
    }
    for node, point in points.items():
        graph.add_node(node, point=point, tags={})
    graph.add_edge(1, 4, length=1100, tags={"highway": "primary", "maxspeed": "60", "lanes": "4"})
    graph.add_edge(1, 2, length=700, tags={"highway": "footway", "surface": "asphalt", "lit": "yes"})
    graph.add_edge(2, 4, length=700, tags={"highway": "residential", "sidewalk": "both"})
    graph.add_edge(1, 3, length=800, tags={"highway": "residential", "sidewalk": "both"})
    graph.add_edge(3, 4, length=800, tags={"highway": "residential", "sidewalk": "both"})
    return graph


class RoutingTests(unittest.TestCase):
    def test_safest_route_uses_time_budget_to_avoid_dangerous_road(self):
        graph = sample_graph()
        fastest = main._fastest_path(graph, 1, 4, "walking", False, False)
        safest = main._safest_path(graph, 1, 4, "walking", False, False, 30)

        self.assertEqual(fastest, [1, 4])
        self.assertNotEqual(safest, fastest)

        origin = main.Point(label="Start", lat=43.44, lon=-79.67)
        destination = main.Point(label="End", lat=43.441, lon=-79.671)
        fast_route = main._serialize_route(graph, fastest, "walking", False, False)
        safe_route = main._serialize_route(graph, safest, "walking", False, False)
        self.assertGreater(safe_route["safety_score"], fast_route["safety_score"])

    def test_route_is_rejected_when_it_exceeds_time_budget(self):
        with self.assertRaises(main.HTTPException) as error:
            main._safest_path(sample_graph(), 1, 4, "walking", False, False, 1)

        self.assertEqual(error.exception.status_code, 422)

    def test_safety_search_limit_still_returns_a_route(self):
        # Hitting the exact-search limit used to fail with a 503; it now falls back to a
        # weighted search that still respects the budget.
        graph = sample_graph()
        with patch.object(main, "MAX_SAFETY_SEARCH_LABELS", 2):
            path = main._safest_path(graph, 1, 4, "walking", False, False, 30)

        self.assertEqual((path[0], path[-1]), (1, 4))
        self.assertLessEqual(main._serialize_route(graph, path, "walking", False, False)["minutes"], 30)

    def test_api_response_contains_comparison_and_sustainability_estimates(self):
        request = main.RouteRequest(
            origin={"label": "Start", "lat": 43.44, "lon": -79.67},
            destination={"label": "End", "lat": 43.441, "lon": -79.671},
            mode="walking",
            budget_minutes=30,
        )
        with patch.object(main, "_fetch_graph", return_value=(sample_graph(), {})):
            result = main.calculate_route(request)

        self.assertIn("fastest", result)
        self.assertIn("safest", result)
        self.assertLessEqual(result["safest"]["minutes"], request.budget_minutes)
        self.assertIn("co2_saved_kg", result["sustainability"])
        self.assertIn("calories_burned", result["sustainability"])

    def test_mode_excludes_paths_marked_inaccessible(self):
        elements = [
            {"type": "node", "id": 1, "lat": 43.44, "lon": -79.67},
            {"type": "node", "id": 2, "lat": 43.441, "lon": -79.67},
            {"type": "node", "id": 3, "lat": 43.442, "lon": -79.67},
            {"type": "way", "id": 10, "nodes": [1, 2], "tags": {"highway": "residential", "foot": "no"}},
            {"type": "way", "id": 11, "nodes": [2, 3], "tags": {"highway": "residential", "bicycle": "no"}},
            {"type": "way", "id": 12, "nodes": [3, 1], "tags": {"highway": "residential", "oneway": "yes"}},
        ]

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return {"elements": elements}

        origin = main.Point(label="Start", lat=43.44, lon=-79.67)
        destination = main.Point(label="End", lat=43.442, lon=-79.67)
        with (
            patch.object(main.requests, "post", return_value=Response()),
            patch.object(
                main.requests,
                "get",
                return_value=Response(),
            ),
        ):
            walking_graph, _ = main._fetch_graph(origin, destination, "walking")
            biking_graph, _ = main._fetch_graph(origin, destination, "biking")

        self.assertNotIn((1, 2), walking_graph.edges)
        self.assertNotIn((2, 3), biking_graph.edges)
        self.assertIn((3, 1), biking_graph.edges)
        self.assertNotIn((1, 3), biking_graph.edges)

    def test_disconnected_osm_graph_uses_connected_city_network(self):
        origin = main.Point(label="Start", lat=43.444, lon=-79.669)
        destination = main.Point(label="End", lat=43.445, lon=-79.668)
        south, west, north, east = main._bbox(origin, destination)
        cache_key = ("walking", round(south, 5), round(west, 5), round(north, 5), round(east, 5))
        main.GRAPH_CACHE.pop(cache_key, None)

        elements = [
            {"type": "node", "id": 1, "lat": 43.444, "lon": -79.669},
            {"type": "node", "id": 2, "lat": 43.4439, "lon": -79.669},
            {"type": "node", "id": 3, "lat": 43.445, "lon": -79.668},
            {"type": "node", "id": 4, "lat": 43.4451, "lon": -79.668},
            {"type": "way", "id": 10, "nodes": [1, 2], "tags": {"highway": "residential"}},
            {"type": "way", "id": 11, "nodes": [3, 4], "tags": {"highway": "residential"}},
        ]

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return {"elements": elements}

        road_url = main.CITY_LAYERS["Oakville road network"][0]
        city_line = [[-79.669, 43.444], [-79.668, 43.445]]

        def city_features(url, out_fields, bbox):
            if url != road_url:
                return []
            return [{
                "geometry": {"type": "LineString", "coordinates": city_line},
                "properties": {"STREET_NAME": "Test Street", "SPEED_LIMIT": 40},
            }]

        try:
            with (
                patch.object(main.requests, "post", return_value=Response()),
                patch.object(main, "_fetch_city_features", side_effect=city_features),
            ):
                graph, metadata = main._fetch_graph(origin, destination, "walking")

            self.assertEqual(
                metadata["routing_network"],
                "Oakville GIS network (OpenStreetMap disconnected)",
            )
            start = main._nearest_node(graph, (origin.lat, origin.lon))
            end = main._nearest_node(graph, (destination.lat, destination.lon))
            self.assertTrue(nx.has_path(graph, start, end))
        finally:
            main.GRAPH_CACHE.pop(cache_key, None)

    def test_city_trail_and_cycleway_layers_enrich_route_edges(self):
        graph = sample_graph()
        line = [[-79.6700, 43.4400], [-79.6710, 43.4410]]
        datasets = {
            "Oakville trails": [
                {
                    "geometry": {"type": "LineString", "coordinates": line},
                    "properties": {
                        "ASSET_TYPE": "Multi-use",
                        "SURFACE_TYPE": "Asphalt",
                        "WINTERMAINTENANCE": "Works Operations",
                    },
                }
            ],
            "Oakville sidewalks": [],
            "Oakville cycling facilities": [
                {
                    "geometry": {"type": "LineString", "coordinates": line},
                    "properties": {"type_bk": "Buffered Bike Lane"},
                }
            ],
            "Oakville road network": [
                {
                    "geometry": {"type": "LineString", "coordinates": line},
                    "properties": {"SPEED_LIMIT": 60, "STREET_NAME": "Test Street"},
                }
            ],
        }

        matched = main._attach_city_attributes(graph, datasets)
        edge = graph[1][4]["tags"]

        self.assertIn("Oakville trails", matched)
        self.assertEqual(edge["oakville:trail_asset_type"], "Multi-use")
        self.assertEqual(edge["oakville:cycle_facility"], "Buffered Bike Lane")
        self.assertEqual(edge["oakville:speed_limit"], 60)
        self.assertLess(
            main._edge_cost({"tags": edge}, "biking", False, False)[0],
            main._edge_cost(
                {"tags": {"highway": "primary", "maxspeed": "60", "lanes": "4"}},
                "biking",
                False,
                False,
            )[0],
        )

    def test_city_fallback_uses_road_direction_and_mode_specific_paths(self):
        road_line = [[-79.6700, 43.4400], [-79.6710, 43.4410]]
        bike_line = [[-79.6710, 43.4410], [-79.6720, 43.4420]]
        datasets = {
            "Oakville trails": [],
            "Oakville sidewalks": [
                {
                    "geometry": {"type": "LineString", "coordinates": road_line},
                    "properties": {"ASSET_TYPE": "Sidewalk"},
                }
            ],
            "Oakville cycling facilities": [
                {
                    "geometry": {"type": "LineString", "coordinates": bike_line},
                    "properties": {"type_bk": "Buffered Bike Lane"},
                }
            ],
            "Oakville road network": [
                {
                    "geometry": {"type": "LineString", "coordinates": road_line},
                    "properties": {"ONEWAY": "FT", "SPEED_LIMIT": 50},
                }
            ],
        }

        walking, _ = main._build_city_graph(datasets, "walking")
        biking, _ = main._build_city_graph(datasets, "biking")
        road_start, road_end = (-79.67, 43.44), (-79.671, 43.441)
        bike_start, bike_end = (-79.671, 43.441), (-79.672, 43.442)

        self.assertIn(road_start, walking)
        self.assertIn(road_end, walking)
        self.assertIn(road_end, biking[road_start])
        self.assertNotIn(road_start, biking[road_end])
        self.assertNotIn(bike_end, walking)
        self.assertIn(bike_start, biking)
        self.assertIn(bike_end, biking[bike_start])


def grid_graph(size: int = 4, seed: int = 7) -> nx.DiGraph:
    rng = random.Random(seed)
    tag_options = [
        {"highway": "primary", "maxspeed": "60", "lanes": "4"},
        {"highway": "secondary"},
        {"highway": "residential", "sidewalk": "both"},
        {"highway": "footway", "surface": "asphalt", "lit": "yes"},
        {"highway": "path", "surface": "gravel"},
        {"highway": "cycleway", "lit": "no"},
    ]
    graph = nx.DiGraph()
    for row in range(size):
        for col in range(size):
            graph.add_node((row, col), point=(43.44 + row * 0.004, -79.67 + col * 0.004), tags={})
    for row in range(size):
        for col in range(size):
            for d_row, d_col in ((0, 1), (1, 0)):
                other = (row + d_row, col + d_col)
                if other not in graph:
                    continue
                tags = rng.choice(tag_options)
                length = rng.uniform(250, 700)
                graph.add_edge((row, col), other, length=length, tags=dict(tags))
                graph.add_edge(other, (row, col), length=length, tags=dict(tags))
    return graph


def reference_metrics(graph, path, mode, after_dark, bad_weather):
    minutes = risk = 0.0
    for a, b in zip(path, path[1:]):
        edge = graph[a][b]
        risk_factor, speed = main._edge_cost(edge, mode, after_dark, bad_weather)
        minutes += edge["length"] / (speed * 1000 / 60)
        risk += edge["length"] / 1000 * risk_factor + main._node_risk(graph, b)
        big_rank, crossing = main._big_road_at(graph, b)
        if main.ROAD_CLASS_RANK[main._road_class(edge["tags"])] < big_rank:
            risk += crossing
        risk += edge["tags"].get("oakville:crossing_risk", 0.0)
    return minutes, risk


class PerformanceRefactorTests(unittest.TestCase):
    def test_grid_nearest_node_matches_brute_force(self):
        rng = random.Random(3)
        graph = nx.DiGraph()
        for node in range(500):
            graph.add_node(node, point=(43.40 + rng.random() * 0.08, -79.75 + rng.random() * 0.1), tags={})
        for _ in range(200):
            point = (43.38 + rng.random() * 0.12, -79.77 + rng.random() * 0.14)
            expected = min(graph.nodes, key=lambda n: main._distance_m(graph.nodes[n]["point"], point))
            actual = main._nearest_node(graph, point)
            self.assertAlmostEqual(
                main._distance_m(graph.nodes[actual]["point"], point),
                main._distance_m(graph.nodes[expected]["point"], point),
            )

    def test_safest_path_matches_brute_force_optimum(self):
        for mode, after_dark, bad_weather in (
            ("walking", False, False),
            ("biking", True, False),
            ("walking", True, True),
        ):
            graph = grid_graph()
            start, end = (0, 0), (3, 3)
            candidates = [
                reference_metrics(graph, path, mode, after_dark, bad_weather)
                for path in nx.all_simple_paths(graph, start, end)
            ]
            fastest = min(minutes for minutes, _ in candidates)
            for factor in (1.0, 1.15, 1.5, 3.0):
                budget = fastest * factor + 1e-6
                best_risk = min(risk for minutes, risk in candidates if minutes <= budget)
                path = main._safest_path(graph, start, end, mode, after_dark, bad_weather, budget)
                minutes, risk = reference_metrics(graph, path, mode, after_dark, bad_weather)
                self.assertLessEqual(minutes, budget + 1e-6)
                self.assertAlmostEqual(risk, best_risk, places=9)

    def test_search_limit_falls_back_to_a_route_within_budget(self):
        graph = grid_graph(size=5, seed=11)
        start, end = (0, 0), (4, 4)
        candidates = [
            reference_metrics(graph, path, "walking", False, False)
            for path in nx.all_simple_paths(graph, start, end)
        ]
        fastest = min(minutes for minutes, _ in candidates)
        for factor in (1.0, 1.2, 1.6, 3.0):
            budget = fastest * factor + 1e-6
            best_risk = min(risk for minutes, risk in candidates if minutes <= budget)
            fastest_risk = min(candidates)[1]
            with patch.object(main, "MAX_SAFETY_SEARCH_LABELS", 3):
                path = main._safest_path(graph, start, end, "walking", False, False, budget)
            minutes, risk = reference_metrics(graph, path, "walking", False, False)
            self.assertLessEqual(minutes, budget + 1e-6)
            self.assertLessEqual(risk, fastest_risk + 1e-9)  # Never worse than the fastest route.
            self.assertGreaterEqual(risk, best_risk - 1e-9)

    def test_route_request_does_not_mutate_cached_graph(self):
        graph = grid_graph()
        nodes, edges = graph.number_of_nodes(), graph.number_of_edges()
        request = main.RouteRequest(
            origin={"label": "Start", "lat": 43.4401, "lon": -79.6699},
            destination={"label": "End", "lat": 43.4519, "lon": -79.6581},
            mode="walking",
            budget_minutes=120,
        )
        with patch.object(main, "_fetch_graph", return_value=(graph, {})):
            result = main.calculate_route(request)

        self.assertEqual(graph.number_of_nodes(), nodes)
        self.assertEqual(graph.number_of_edges(), edges)
        self.assertNotIn("__route_origin__", graph)
        self.assertLessEqual(result["safest"]["minutes"], request.budget_minutes)


class SafetyWeightingTests(unittest.TestCase):
    EDGES = {
        "multi-use trail": {"highway": "path", "oakville:trail_asset_type": "Multi-use"},
        "park path": {"highway": "path", "surface": "asphalt"},
        "residential": {"highway": "residential"},
        "collector": {"highway": "tertiary"},
        "arterial": {"highway": "primary"},
        "fast wide arterial": {"highway": "primary", "maxspeed": "70", "lanes": "4"},
    }

    def risk(self, tags, mode):
        return main._edge_cost({"tags": tags}, mode, False, False)[0]

    def test_edge_risk_prefers_trails_then_residential_then_big_roads(self):
        for mode in ("walking", "biking"):
            risks = [self.risk(tags, mode) for tags in self.EDGES.values()]
            self.assertEqual(risks, sorted(risks), mode)
            self.assertEqual(len(set(risks)), len(risks), mode)

    def test_sidewalk_ranks_between_trail_and_residential_road(self):
        sidewalk = self.risk({"highway": "footway", "oakville:sidewalk": "Sidewalk"}, "walking")
        self.assertLess(self.risk(self.EDGES["park path"], "walking"), sidewalk)
        self.assertLess(sidewalk, self.risk(self.EDGES["residential"], "walking"))

    def test_bike_lane_on_arterial_is_still_riskier_than_trail_and_residential(self):
        lane = {"highway": "primary", "oakville:cycle_facility": "Bike Lane"}
        self.assertLess(self.risk(lane, "biking"), self.risk(self.EDGES["arterial"], "biking"))
        self.assertGreater(self.risk(lane, "biking"), self.risk(self.EDGES["residential"], "biking"))
        self.assertGreater(self.risk(lane, "biking"), self.risk(self.EDGES["multi-use trail"], "biking"))

    def star(self, tags_by_arm, centre_tags=None):
        graph = nx.DiGraph()
        graph.add_node("c", point=(43.44, -79.67), tags=centre_tags or {})
        for index, tags in enumerate(tags_by_arm):
            graph.add_node(index, point=(43.44 + index * 0.001, -79.67), tags={})
            graph.add_edge("c", index, length=100, tags=tags)
            graph.add_edge(index, "c", length=100, tags=tags)
        return graph

    def test_mid_block_points_are_not_intersections(self):
        road = {"highway": "primary"}
        self.assertEqual(main._node_risk(self.star([road, road]), "c"), 0.0)

    def test_intersection_risk_scales_with_biggest_road_and_signals_help(self):
        path, local, arterial = {"highway": "path"}, {"highway": "residential"}, {"highway": "primary"}
        trail_junction = main._node_risk(self.star([path, path, path]), "c")
        residential = main._node_risk(self.star([local, local, local, local]), "c")
        big = main._node_risk(self.star([arterial, arterial, local, local]), "c")
        signalled = main._node_risk(
            self.star([arterial, arterial, local, local], {"highway": "traffic_signals"}), "c"
        )
        self.assertLess(trail_junction, residential)
        self.assertLess(residential, big)
        self.assertLess(signalled, big)

    def test_route_takes_slightly_longer_trail_over_residential_and_arterial(self):
        graph = nx.DiGraph()
        points = {"s": (43.440, -79.670), "a": (43.441, -79.670), "t": (43.441, -79.669),
                  "r": (43.442, -79.670), "e": (43.443, -79.670)}
        for node, point in points.items():
            graph.add_node(node, point=point, tags={})
        legs = [
            ("s", "a", 600, {"highway": "primary", "maxspeed": "60"}),
            ("a", "e", 600, {"highway": "primary", "maxspeed": "60"}),
            ("s", "r", 700, {"highway": "residential"}),
            ("r", "e", 700, {"highway": "residential"}),
            ("s", "t", 800, {"highway": "path", "oakville:trail_asset_type": "Multi-use"}),
            ("t", "e", 800, {"highway": "path", "oakville:trail_asset_type": "Multi-use"}),
        ]
        for start, end, length, tags in legs:
            graph.add_edge(start, end, length=length, tags=tags)
            graph.add_edge(end, start, length=length, tags=tags)

        self.assertEqual(main._fastest_path(graph, "s", "e", "walking", False, False), ["s", "a", "e"])
        self.assertEqual(main._safest_path(graph, "s", "e", "walking", False, False, 30), ["s", "t", "e"])
        self.assertEqual(main._safest_path(graph, "s", "e", "walking", False, False, 19), ["s", "r", "e"])

        request = main.RouteRequest(
            origin={"label": "S", "lat": 43.440, "lon": -79.670},
            destination={"label": "E", "lat": 43.443, "lon": -79.670},
            mode="walking",
            budget_minutes=19,
        )
        with patch.object(main, "_fetch_graph", return_value=(graph, {})):
            result = main.calculate_route(request)
        unlimited = result["safest_without_limit"]
        self.assertGreater(unlimited["minutes"], request.budget_minutes)
        self.assertGreater(unlimited["safety_score"], result["safest"]["safety_score"])


def line(coordinates, **properties):
    return {"geometry": {"type": "LineString", "coordinates": coordinates}, "properties": properties}


def city_datasets(trails=(), sidewalks=(), cycling=(), roads=()):
    return {
        "Oakville trails": list(trails),
        "Oakville sidewalks": list(sidewalks),
        "Oakville cycling facilities": list(cycling),
        "Oakville road network": list(roads),
    }


class CityNetworkConnectivityTests(unittest.TestCase):
    # Extra vertices away from the trail keep the road the clearly larger (main) network.
    ROAD = line(
        [[-79.6800, 43.4400], [-79.6700, 43.4400], [-79.6690, 43.4400], [-79.6680, 43.4400]],
        SPEED_LIMIT=50, STREET_NAME="Main",
    )

    def test_trail_ending_mid_road_segment_is_joined_for_biking(self):
        # Trail stops ~6 m north of the road, half-way along a single road segment.
        trail = line([[-79.6750, 43.44005], [-79.6750, 43.4450]], ASSET_TYPE="Multi-use")
        graph, _ = main._build_city_graph(city_datasets(trails=[trail], roads=[self.ROAD]), "biking")

        self.assertTrue(nx.has_path(graph, (-79.68, 43.44), (-79.675, 43.445)))
        self.assertTrue(nx.has_path(graph, (-79.675, 43.445), (-79.67, 43.44)))

    def test_stranded_trail_is_bridged_to_main_network_within_20m(self):
        # Ends ~15 m from the road: beyond the first 12 m pass, inside the island bridge.
        trail = line([[-79.6750, 43.44014], [-79.6750, 43.4450]], ASSET_TYPE="Multi-use")
        graph, _ = main._build_city_graph(city_datasets(trails=[trail], roads=[self.ROAD]), "biking")

        self.assertTrue(nx.has_path(graph, (-79.68, 43.44), (-79.675, 43.445)))

    def test_lines_further_than_20m_stay_separate(self):
        trail = line([[-79.6750, 43.4404], [-79.6750, 43.4450]], ASSET_TYPE="Multi-use")
        graph, _ = main._build_city_graph(city_datasets(trails=[trail], roads=[self.ROAD]), "biking")

        self.assertFalse(nx.has_path(graph, (-79.68, 43.44), (-79.675, 43.445)))

    def test_freeways_are_not_routable(self):
        freeway = line([[-79.69, 43.45], [-79.68, 43.45]], SPEED_LIMIT=100, STREET_NAME="QEW")
        for mode in ("walking", "biking"):
            graph, _ = main._build_city_graph(city_datasets(roads=[freeway, self.ROAD]), mode)
            self.assertNotIn((-79.69, 43.45), graph, mode)
            self.assertIn((-79.68, 43.44), graph, mode)

    def test_route_endpoints_snap_to_main_network_not_nearby_fragment(self):
        graph = nx.DiGraph()
        chain = [(43.4400 + i * 0.001, -79.6700) for i in range(6)]
        for index, point in enumerate(chain):
            graph.add_node(index, point=point, tags={})
        for index in range(5):
            graph.add_edge(index, index + 1, length=111, tags={"highway": "residential"})
            graph.add_edge(index + 1, index, length=111, tags={"highway": "residential"})
        graph.add_node("island-a", point=(43.4400, -79.6690), tags={})
        graph.add_node("island-b", point=(43.4401, -79.6690), tags={})
        graph.add_edge("island-a", "island-b", length=11, tags={"highway": "path"})
        graph.add_edge("island-b", "island-a", length=11, tags={"highway": "path"})

        self.assertEqual(main._nearest_node(graph, (43.4400, -79.6689)), "island-a")
        self.assertIn(main._snap_to_network(graph, (43.4400, -79.6689)), range(6))


class RoadCrossingTests(unittest.TestCase):
    def two_way(self, graph, a, b, length, tags):
        graph.add_edge(a, b, length=length, tags=dict(tags))
        graph.add_edge(b, a, length=length, tags=dict(tags))

    def test_stepping_onto_arterial_costs_but_riding_along_it_does_not(self):
        graph = nx.DiGraph()
        for node, point in {"side": (43.4400, -79.6700), "j": (43.4410, -79.6700), "a1": (43.4410, -79.6710),
                            "a2": (43.4410, -79.6690)}.items():
            graph.add_node(node, point=point, tags={})
        arterial = {"highway": "primary", "maxspeed": "60"}
        self.two_way(graph, "side", "j", 100, {"highway": "residential"})
        self.two_way(graph, "a1", "j", 80, arterial)
        self.two_way(graph, "j", "a2", 80, arterial)
        view = main._RoutingView(graph, "walking", False, False)

        along = view.metrics("a1", "j")[1]
        onto = view.metrics("side", "j")[1]
        expected = main.CROSSING_RISK[3] * main.FAST_WIDE_CROSSING_FACTOR
        self.assertAlmostEqual(onto - (0.1 * 0.6 + main._node_risk(graph, "j")), expected)
        self.assertAlmostEqual(along - (0.08 * main.ROAD_CLASS_RISK["arterial"] * 1.5 + main._node_risk(graph, "j")), 0)

    def test_sidewalk_line_across_arterial_is_tagged_but_trail_is_not(self):
        road = line([[-79.6720, 43.4420], [-79.6680, 43.4420]], SPEED_LIMIT=60)
        sidewalk = line([[-79.6700, 43.4415], [-79.6700, 43.4425]], ASSET_TYPE="Sidewalk")
        trail = line([[-79.6690, 43.4415], [-79.6690, 43.4425]], ASSET_TYPE="Multi-use")
        graph, _ = main._build_city_graph(city_datasets(roads=[road], sidewalks=[sidewalk], trails=[trail]), "walking")

        tagged = {(data["tags"].get("highway"), bool(data["tags"].get("oakville:trail_asset_type")))
                  for _, _, data in graph.edges(data=True) if data["tags"].get("oakville:crossing_risk")}
        self.assertEqual(tagged, {("footway", False)})
        crossing = next(d for _, _, d in graph.edges(data=True) if d["tags"].get("oakville:crossing_risk"))
        self.assertAlmostEqual(crossing["tags"]["oakville:crossing_risk"],
                               main.CROSSING_RISK[3] * main.FAST_WIDE_CROSSING_FACTOR)

    def test_safest_walk_prefers_one_crossing_over_two(self):
        graph = nx.DiGraph()
        for node in ("s", "e", "m"):
            graph.add_node(node, point=(43.44, -79.67), tags={})
        cross = {"highway": "footway", "oakville:crossing_risk": 0.6}
        self.two_way(graph, "s", "e", 300, cross)  # Direct, one crossing.
        self.two_way(graph, "s", "m", 160, cross)  # Shorter legs, two crossings.
        self.two_way(graph, "m", "e", 160, cross)
        self.assertEqual(main._safest_path(graph, "s", "e", "walking", False, False, 30), ["s", "e"])


class CrossingControlTests(unittest.TestCase):
    def point(self, lon, lat, **properties):
        return {"geometry": {"type": "Point", "coordinates": [lon, lat]}, "properties": properties}

    def test_town_signals_and_existing_crossovers_discount_crossings(self):
        road = line([[-79.6720, 43.4420], [-79.6680, 43.4420]], SPEED_LIMIT=60)
        signalled = line([[-79.6710, 43.4415], [-79.6710, 43.4425]], ASSET_TYPE="Sidewalk")
        crossover = line([[-79.6700, 43.4415], [-79.6700, 43.4425]], ASSET_TYPE="Sidewalk")
        planned = line([[-79.6690, 43.4415], [-79.6690, 43.4425]], ASSET_TYPE="Sidewalk")
        datasets = city_datasets(roads=[road], sidewalks=[signalled, crossover, planned])
        graph, _ = main._build_city_graph(datasets, "walking")
        datasets["Oakville traffic signals"] = [self.point(-79.6710, 43.4420, INTERSECTION="A/B")]
        datasets["Oakville pedestrian crossovers"] = [
            self.point(-79.6700, 43.4420, Status="Existing"),
            self.point(-79.6690, 43.4420, Status="Upcoming"),
        ]
        main._apply_crossing_controls(graph, datasets)

        full = main.CROSSING_RISK[3] * main.FAST_WIDE_CROSSING_FACTOR
        risks = {}
        for start, end, data in graph.edges(data=True):
            if data["tags"].get("oakville:crossing_risk"):
                risks[round(start[0], 4)] = data["tags"]["oakville:crossing_risk"]
        self.assertAlmostEqual(risks[-79.671], full * main.SIGNAL_CROSSING_FACTOR)
        self.assertAlmostEqual(risks[-79.67], full * main.CROSSOVER_CROSSING_FACTOR)
        self.assertAlmostEqual(risks[-79.669], full)  # Not built yet: no discount.

    def test_route_detours_up_to_about_400_m_of_sidewalk_to_cross_at_a_light(self):
        sidewalk = {"highway": "footway", "oakville:sidewalk": "Sidewalk"}
        unsignalled = main.CROSSING_RISK[3] * main.FAST_WIDE_CROSSING_FACTOR
        for detour_m, expected in ((350, "light"), (450, "direct")):
            graph = nx.DiGraph()
            for node in ("s", "e", "light"):
                graph.add_node(node, point=(43.44, -79.67), tags={})
            graph.add_edge("s", "e", length=30, tags={**sidewalk, "oakville:crossing_risk": unsignalled})
            graph.add_edge("s", "light", length=detour_m / 2, tags=dict(sidewalk))
            graph.add_edge("light", "e", length=30 + detour_m / 2, tags={
                **sidewalk, "oakville:crossing_risk": unsignalled * main.SIGNAL_CROSSING_FACTOR,
            })
            path = main._safest_path(graph, "s", "e", "walking", False, False, 60)
            self.assertEqual("light" if "light" in path else "direct", expected, detour_m)

    def test_route_lists_lights_and_crossovers_it_passes(self):
        graph = nx.DiGraph()
        graph.add_node("a", point=(43.4400, -79.6700), tags={})
        graph.add_node("b", point=(43.4420, -79.6700), tags={})
        graph.add_edge("a", "b", length=222, tags={"highway": "footway"})
        datasets = {
            "Oakville traffic signals": [self.point(-79.6700, 43.44005)],  # ~6 m from a
            "Oakville pedestrian crossovers": [
                self.point(-79.6700, 43.44195, Status="Existing"),  # ~6 m from b
                self.point(-79.6650, 43.4410, Status="Existing"),  # 400 m away
            ],
        }
        main._apply_crossing_controls(graph, datasets)
        route = main._serialize_route(graph, ["a", "b"], "walking", False, False)
        self.assertEqual([control["kind"] for control in route["controls"]], ["signals", "crossover"])

    def test_point_layers_are_cached_with_bounds(self):
        self.assertEqual(main._feature_bounds(self.point(-79.67, 43.44)), (-79.67, 43.44, -79.67, 43.44))


class HairpinTests(unittest.TestCase):
    def test_out_and_back_along_a_doubled_line_is_cut_but_real_v_junction_is_kept(self):
        graph = nx.DiGraph()
        tags = {"highway": "path"}
        # a -> b -> tip along line A, hop to line B 1 m away, then back along B past b: a doubled line.
        points = {
            "a": (43.44000, -79.67000), "b": (43.44030, -79.67000), "tip": (43.44060, -79.67000),
            "tip2": (43.44060, -79.66999), "b2": (43.44030, -79.66996), "c": (43.44030, -79.66900),
        }
        for node, point in points.items():
            graph.add_node(node, point=point, tags={})
        for u, v in (("a", "b"), ("b", "tip"), ("tip", "tip2"), ("tip2", "b2"), ("b2", "c")):
            graph.add_edge(u, v, length=main._distance_m(points[u], points[v]), tags=dict(tags))
        view = main._RoutingView(graph, "walking", False, False)
        trimmed = main._trim_hairpins(view, ["a", "b", "tip", "tip2", "b2", "c"])
        self.assertEqual(trimmed, ["a", "b", "b2", "c"])
        self.assertLess(main._serialize_route(view, trimmed, "walking", False, False)["distance_km"], 0.13)

        # Two trails meeting at a footbridge: legs 30+ m apart must not be cut across.
        view = main._RoutingView(graph, "walking", False, False)
        graph.nodes["b2"]["point"] = (43.44030, -79.66960)
        self.assertEqual(main._trim_hairpins(view, ["a", "b", "tip", "tip2", "b2", "c"]),
                         ["a", "b", "tip", "tip2", "b2", "c"])


class ServerlessDeploymentTests(unittest.TestCase):
    def test_postgres_gets_its_placeholders_and_id_type(self):
        executed = []

        class FakeCursor:
            rowcount = 1

            def execute(self, sql, params):
                executed.append((sql, params))

            def fetchone(self):
                return (7,)

        class FakeConnection:
            def cursor(self):
                return FakeCursor()

            def commit(self):
                executed.append("commit")

            def rollback(self):
                executed.append("rollback")

            def close(self):
                pass

        database = storage.Database(Path("unused"), "postgresql://example")
        with patch.object(database, "_connect", return_value=FakeConnection()):
            with database.transaction(["CREATE TABLE t (id {serial}, v TEXT)"]) as transaction:
                new_id = transaction.insert("INSERT INTO t (v) VALUES (?)", ("x",))
        self.assertEqual(new_id, 7)
        self.assertEqual(executed[0], ("CREATE TABLE t (id BIGSERIAL PRIMARY KEY, v TEXT)", ()))
        self.assertEqual(executed[1], ("INSERT INTO t (v) VALUES (%s) RETURNING id", ("x",)))
        self.assertEqual(executed[-1], "commit")

    def test_forwarded_ip_is_only_trusted_on_vercel(self):
        request = SimpleNamespace(headers={"x-real-ip": "203.0.113.5"}, client=SimpleNamespace(host="10.0.0.1"))
        with patch.object(main, "SERVERLESS", False):
            self.assertEqual(main._client_address(request), "10.0.0.1")
        with patch.object(main, "SERVERLESS", True):
            self.assertEqual(main._client_address(request), "203.0.113.5")

    def test_serverless_loads_missing_town_layers_during_the_request(self):
        with patch.object(main, "SERVERLESS", True), patch.object(main, "CITY_CACHE_SAVED_AT", {}), \
                patch.object(main, "_refresh_city_layer") as refresh:
            main._ensure_city_cache()
        self.assertEqual(sorted(call.args[0] for call in refresh.call_args_list), sorted(main.CITY_LAYERS))


class NearMissTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.store = main.NearMissStore(Path(self.directory.name) / "reports.sqlite3")
        self.patch = patch.object(main, "NEAR_MISSES", self.store)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.directory.cleanup()

    def two_way(self, graph, a, b, length, tags):
        graph.add_edge(a, b, length=length, tags=dict(tags))
        graph.add_edge(b, a, length=length, tags=dict(tags))

    def twin_streets(self):
        """Two identical residential routes s->e, via junction 'w' (west) or 'x' (east)."""
        graph = nx.DiGraph()
        points = {
            "s": (43.4400, -79.6700), "e": (43.4440, -79.6700),
            "w": (43.4420, -79.6710), "x": (43.4420, -79.6690),
            "w2": (43.4420, -79.6720), "x2": (43.4420, -79.6680),
        }
        for node, point in points.items():
            graph.add_node(node, point=point, tags={})
        street = {"highway": "residential"}
        for junction in ("w", "x"):
            self.two_way(graph, "s", junction, 300, street)
            self.two_way(graph, junction, "e", 300, street)
        # Side streets make w and x real 3-way intersections.
        self.two_way(graph, "w", "w2", 80, street)
        self.two_way(graph, "x", "x2", 80, street)
        return graph

    def test_reports_merge_at_intersection_and_add_capped_decaying_risk(self):
        now = 1_000_000.0
        first = self.store.add(43.4420, -79.6710, "client-a", now=now)
        second = self.store.add(43.44201, -79.67101, "client-b", now=now)  # ~1 m away: same spot

        self.assertEqual((second["lat"], second["lon"]), (first["lat"], first["lon"]))
        self.assertEqual(second["reports"], 2)
        zone = self.store.zones(now=now)[(43.4420, -79.6710)]
        self.assertAlmostEqual(zone["risk"], 2 * main.NEAR_MISS_RISK)
        half_life_later = now + main.NEAR_MISS_HALF_LIFE_DAYS * 86_400
        self.assertAlmostEqual(self.store.zones(now=half_life_later)[(43.4420, -79.6710)]["risk"], main.NEAR_MISS_RISK)
        for index in range(10):
            self.store.add(43.4420, -79.6710, f"client-{index + 10}", now=now)
        self.assertEqual(self.store.zones(now=now)[(43.4420, -79.6710)]["risk"], main.NEAR_MISS_MAX_RISK)

    def test_same_person_cannot_repeat_a_report_or_exceed_daily_limit(self):
        now = 2_000_000.0
        self.store.add(43.4420, -79.6710, "client-a", now=now)
        with self.assertRaises(main.NearMissLimit):
            self.store.add(43.4420, -79.6710, "client-a", now=now + 60)
        self.store.add(43.4420, -79.6710, "client-a", now=now + 86_401)  # Next day is fine.

        with patch.object(main, "NEAR_MISS_DAILY_LIMIT", 2):
            self.store.add(43.5000, -79.7000, "client-b", now=now)
            self.store.add(43.5100, -79.7000, "client-b", now=now)
            with self.assertRaises(main.NearMissLimit):
                self.store.add(43.5200, -79.7000, "client-b", now=now)

    def test_only_reporter_can_undo_within_window(self):
        now = 3_000_000.0
        report = self.store.add(43.4420, -79.6710, "client-a", now=now)
        self.assertFalse(self.store.remove(report["id"], "client-b", now=now + 5))
        self.assertTrue(self.store.remove(report["id"], "client-a", now=now + 5))
        late = self.store.add(43.4420, -79.6710, "client-c", now=now)
        self.assertFalse(self.store.remove(late["id"], "client-c", now=now + main.NEAR_MISS_UNDO_S + 1))

    def test_client_key_hides_address(self):
        key = self.store.client_key("203.0.113.7")
        self.assertNotIn("203.0.113.7", key)
        self.assertEqual(key, self.store.client_key("203.0.113.7"))
        self.assertNotEqual(key, self.store.client_key("203.0.113.8"))

    def test_planning_hotspots_aggregate_only_the_previous_year(self):
        now = 5_000_000.0
        self.store.add(43.4420, -79.6710, "client-a", now=now)
        self.store.add(43.4420, -79.6710, "client-b", now=now)
        self.store.add(
            43.4420,
            -79.6710,
            "client-c",
            now=now - 366 * 86_400,
        )

        self.assertEqual(
            self.store.planning_hotspots(now=now),
            [{"lat": 43.4420, "lon": -79.6710, "reports": 2}],
        )

    def test_planning_report_exports_counts_and_nearby_town_context_only(self):
        self.store.add(43.4420, -79.6710, "reporter-secret", now=time.time())
        road = {
            "geometry": {
                "type": "LineString",
                "coordinates": [[-79.6711, 43.4420], [-79.6709, 43.4420]],
            },
            "properties": {"STREET_NAME": "Main Street", "SPEED_LIMIT": 40},
        }
        with patch.dict(
            main.CITY_CACHE,
            {"Oakville road network": [(main._feature_bounds(road), road)]},
            clear=True,
        ):
            response = main.download_planning_report()

        report = response.body.decode("utf-8")
        self.assertEqual(response.status_code, 200)
        self.assertIn("reports_last_365_days", report)
        self.assertIn("Main Street", report)
        self.assertIn("40", report)
        self.assertNotIn("reporter-secret", report)
        self.assertIn("unverified", report)

    def test_csv_text_is_safe_to_open_in_spreadsheets(self):
        self.assertEqual(main._csv_safe_text("=1+1"), "'=1+1")

    def test_safest_route_avoids_reported_intersection_and_score_drops(self):
        graph = self.twin_streets()
        before = main._safest_path(graph, "s", "e", "walking", False, False, 30)
        reported = before[1]
        avoided_score = main._serialize_route(graph, before, "walking", False, False)["safety_score"]
        lat, lon = graph.nodes[reported]["point"]
        self.store.add(lat, lon, "client-a")

        after = main._safest_path(graph, "s", "e", "walking", False, False, 30)
        self.assertNotIn(reported, after)
        through_reported = main._serialize_route(graph, before, "walking", False, False)["safety_score"]
        self.assertLess(through_reported, avoided_score)

    def test_serialized_route_includes_only_its_near_miss_reports(self):
        graph = self.twin_streets()
        west = graph.nodes["w"]["point"]
        east = graph.nodes["x"]["point"]
        self.store.add(*west, "client-a")
        self.store.add(*west, "client-b")
        self.store.add(*east, "client-c")

        route = main._serialize_route(graph, ["s", "w", "e"], "walking", False, False)

        self.assertEqual(
            route["near_miss_alerts"],
            [{"lat": west[0], "lon": west[1], "reports": 2}],
        )

    def test_report_api_snaps_to_nearest_intersection(self):
        graph = self.twin_streets()
        request = SimpleNamespace(client=SimpleNamespace(host="198.51.100.4"))
        spot = main.NearMissReport(lat=43.44215, lon=-79.67105)  # ~17 m from junction w
        with patch.object(main, "_fetch_graph", return_value=(graph, {})):
            saved = main.report_near_miss(spot, request)
            with self.assertRaises(main.HTTPException) as duplicate:
                main.report_near_miss(spot, request)

        self.assertEqual((saved["lat"], saved["lon"]), graph.nodes["w"]["point"])
        self.assertEqual(duplicate.exception.status_code, 429)
        listed = main.list_near_misses(south=43.43, west=-79.68, north=43.45, east=-79.66)
        self.assertEqual(listed, [{"lat": 43.442, "lon": -79.671, "reports": 1, "risk": main.NEAR_MISS_RISK}])

    def test_report_far_from_any_intersection_is_rejected(self):
        graph = self.twin_streets()
        request = SimpleNamespace(client=SimpleNamespace(host="198.51.100.4"))
        with patch.object(main, "_fetch_graph", return_value=(graph, {})):
            with self.assertRaises(main.HTTPException) as error:
                main.report_near_miss(main.NearMissReport(lat=43.4300, lon=-79.6700), request)
        self.assertEqual(error.exception.status_code, 422)


class MapDataCacheTests(unittest.TestCase):
    def setUp(self):
        self.origin = main.Point(label="Start", lat=43.444, lon=-79.669)
        self.destination = main.Point(label="End", lat=43.445, lon=-79.668)
        main.GRAPH_CACHE.clear()
        main.CITY_CACHE.clear()
        main._overpass_skip_until = 0.0

    tearDown = setUp

    def test_cached_layers_are_clipped_locally_without_download(self):
        inside = {
            "geometry": {"type": "LineString", "coordinates": [[-79.669, 43.444], [-79.668, 43.445]]},
            "properties": {"STREET_NAME": "Inside", "SPEED_LIMIT": 40},
        }
        outside = {
            "geometry": {"type": "LineString", "coordinates": [[-79.50, 43.60], [-79.49, 43.61]]},
            "properties": {"STREET_NAME": "Outside", "SPEED_LIMIT": 40},
        }
        for name in main.CITY_LAYERS:
            features = [inside, outside] if name == "Oakville road network" else []
            main.CITY_CACHE[name] = [(main._feature_bounds(f), f) for f in features]

        with (
            patch.object(main.requests, "post", side_effect=main.requests.ConnectionError()),
            patch.object(main, "_fetch_city_features", side_effect=AssertionError("downloaded")),
        ):
            graph, metadata = main._fetch_graph(self.origin, self.destination, "walking")

        road = next(s for s in metadata["sources"] if s["name"] == "Oakville road network")
        self.assertEqual(road["features"], 1)
        self.assertGreater(graph.number_of_edges(), 0)

    def test_overpass_is_skipped_during_cooldown_after_failure(self):
        for name in main.CITY_LAYERS:
            main.CITY_CACHE[name] = []
        with patch.object(main.requests, "post", side_effect=main.requests.Timeout()) as post:
            with self.assertRaises(main.HTTPException):
                main._fetch_graph(self.origin, self.destination, "walking")
            calls_after_failure = post.call_count
            with self.assertRaises(main.HTTPException):
                main._fetch_graph(self.origin, self.destination, "biking")

        self.assertGreater(calls_after_failure, 0)
        self.assertEqual(post.call_count, calls_after_failure)

    def test_city_layer_round_trips_through_disk_cache(self):
        name = "Oakville trails"
        feature = {
            "geometry": {"type": "LineString", "coordinates": [[-79.669, 43.444], [-79.668, 43.445]]},
            "properties": {"ASSET_TYPE": "Multi-use"},
        }
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(main, "CITY_CACHE_DIR", Path(directory)):
                with patch.object(main, "_fetch_city_features", return_value=[feature]) as fetch:
                    main._refresh_city_layer(name)
                    main.CITY_CACHE.clear()
                    main._refresh_city_layer(name)

        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(len(main.CITY_CACHE[name]), 1)


if __name__ == "__main__":
    unittest.main()
