import unittest
from unittest.mock import patch

import networkx as nx

import main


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

    def test_safety_search_limit_is_reported(self):
        graph = sample_graph()
        with patch.object(main, "MAX_SAFETY_SEARCH_LABELS", 2):
            with self.assertRaises(main.HTTPException) as error:
                main._safest_path(graph, 1, 4, "walking", False, False, 30)

        self.assertEqual(error.exception.status_code, 503)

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


if __name__ == "__main__":
    unittest.main()
