import io
import unittest
from unittest.mock import patch

from peru_hospitality_source import API, CATALOG, LICENCE, RESOURCES, peru_hospitality_leads


class PeruHospitalityTests(unittest.TestCase):
    @staticmethod
    def response(csv_data, cursor="", encoding="utf-8-sig", url=None):
        response = io.BytesIO(csv_data.encode(encoding))
        response.geturl = lambda: url or API + RESOURCES[cursor][0]
        return response

    def test_hotel_snapshot_keeps_website_location_and_license_only(self):
        data = (
            "NOMBRE_COMERCIAL;DISTRITO;DEPARTAMENTO;PAGINA_WEB;E_MAIL;TELEF1;REP_LEGAL;RAZON_SOCIAL\n"
            '"Hotel Mirage; Suites";Cajón;Lima;HotelMirage.pe/rooms?ignored=1;name@hotel.pe;12345;Jane Doe;Jane Doe\n'
            ";Cajón;Lima;https://stay.pe;staff@stay.pe;91234;Joe Doe;Joe Doe\n"
            "Links Only;Cajón;Lima;https://facebook.com/links;;123;;\n"
            "Malformed;Cajón;Lima;https://malformed.pe;;;;;extra\n"
        )
        with patch("peru_hospitality_source.urlopen", return_value=self.response(data)) as open_url:
            leads, cursor, done = peru_hospitality_leads("")
        self.assertEqual(open_url.call_args.args[0].full_url, API + RESOURCES[""][0])
        self.assertEqual((cursor, done), ("restaurants", False))
        self.assertEqual(len(leads), 1)
        self.assertEqual(leads[0], {
            "business_name": "Hotel Mirage; Suites",
            "country": "PE",
            "city": "Cajón",
            "region": "Lima",
            "website": "https://hotelmirage.pe/rooms",
            "industry": "Hotels",
            "source_ref": CATALOG + "fb812e8a",
            "signals": {"source_license": LICENCE,
                        "source_attribution": "Ministerio de Comercio Exterior y Turismo (MINCETUR), Directorio Nacional de Prestadores de Servicios Turísticos Calificados"},
        })

    def test_restaurant_snapshot_can_be_cp1252_and_finishes_cycle(self):
        data = (
            "NOMBRE_COMERCIAL;DES_DIST;DES_DEPA;PAGINA_WEB\n"
            "Café Cálido;Barranco;Lima;https://cafecalido.pe\n"
        )
        with patch(
            "peru_hospitality_source.urlopen", return_value=self.response(data, "restaurants", "cp1252")
        ) as open_url:
            leads, cursor, done = peru_hospitality_leads("restaurants")
        self.assertEqual(open_url.call_args.args[0].full_url, API + RESOURCES["restaurants"][0])
        self.assertEqual((cursor, done), ("", True))
        self.assertEqual([lead["business_name"] for lead in leads], ["Café Cálido"])
        self.assertEqual(leads[0]["industry"], "Restaurants")
        self.assertEqual(leads[0]["source_ref"], CATALOG + "8fa001ac")

    def test_invalid_cursor_uses_no_network(self):
        with patch("peru_hospitality_source.urlopen") as open_url:
            for value in (None, 0, "../restaurants"):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    peru_hospitality_leads(value)
        open_url.assert_not_called()

    def test_invalid_snapshot_raises_for_retry(self):
        header = "NOMBRE_COMERCIAL;DISTRITO;DEPARTAMENTO;PAGINA_WEB\n"
        fixtures = (
            "unrelated;header\n",
            header,
            header + "Hotel;Lima",
            header + "Hotel;Lima;Lima;https://hotel.pe;unexpected",
        )
        for data in fixtures:
            with self.subTest(data=data), patch("peru_hospitality_source.urlopen", return_value=self.response(data)):
                with self.assertRaises(ValueError):
                    peru_hospitality_leads("")

    def test_limits_snapshot_size_and_rejects_unexpected_host(self):
        with patch("peru_hospitality_source.MAX_BYTES", 10), patch(
            "peru_hospitality_source.urlopen", return_value=self.response("more than ten bytes")
        ):
            with self.assertRaisesRegex(ValueError, "byte limit"):
                peru_hospitality_leads("")
        with patch(
            "peru_hospitality_source.urlopen", return_value=self.response("", url="https://elsewhere.pe/file.csv")
        ):
            with self.assertRaisesRegex(ValueError, "download host"):
                peru_hospitality_leads("")
