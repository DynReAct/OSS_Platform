import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from dynreact.base.model import Site, Snapshot, Equipment, Process
from fastapi import Response

# Must come before all app imports
try:
    from TestSetup import TestSetup
except ImportError:  # depends on whether the unittest module is used or not
    from tests.integrationtests.TestSetup import TestSetup


class HealthEndpointTest(unittest.TestCase):
    """The /health probe used by container orchestration and monitoring."""

    process = "testProcess"

    @classmethod
    def setUpClass(cls):
        plants = [Equipment(id=0, name_short="Plant0", process=cls.process)]
        site = Site(processes=[Process(name_short=cls.process, process_ids=[0])], equipment=plants,
                    storages=[], material_categories=[])
        orders = [TestSetup.create_order("a", range(1), 10)]
        snapshot = Snapshot(timestamp=datetime(2024, 5, 1, tzinfo=timezone.utc), orders=orders,
                            material=TestSetup.create_coils_for_orders(orders, 0), inline_material={}, lots={})
        TestSetup.set_test_providers(site, snapshot, {"a": {}})
        from dynreact.service import service
        cls.service = service
        cls.site = site

    def test_health_reports_ok_when_site_is_available(self):
        response = Response()
        with patch.object(self.service.state, "get_site", return_value=self.site):
            result = self.service.health(response)
        self.assertEqual(result.status, 0)
        self.assertIsNotNone(result.running_since)
        self.assertNotEqual(response.status_code, 503)

    def test_health_reports_503_when_site_is_unavailable(self):
        response = Response()
        with patch.object(self.service.state, "get_site", side_effect=ConnectionError("config service down")):
            result = self.service.health(response)
        self.assertEqual(result.status, 1)
        self.assertEqual(response.status_code, 503)
        self.assertIn("ConnectionError", result.reason)
        self.assertNotIn("config service down", result.reason)  # no internal details leak

    def test_health_route_is_registered_without_authentication(self):
        routes = {route.path: route for route in self.service.fastapi_app.routes}
        self.assertIn("/health", routes)
        self.assertIn("/metrics", routes)
        self.assertEqual(len(routes["/health"].dependant.dependencies), 0)


if __name__ == "__main__":
    unittest.main()
