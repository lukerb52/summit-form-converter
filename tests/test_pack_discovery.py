"""Sibling checkout discovery must not depend on an environment override."""
import os
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import contentpacks as cp


class CheckoutDiscoveryTests(unittest.TestCase):
    def test_both_sibling_directory_spellings_are_discovered(self):
        workspace = Path(tempfile.gettempdir()).resolve() / 'example-workspace'
        # A source run: bundle_root() is the checkout (modules in its src/), beside the packs.
        with patch('appinfo.bundle_root', return_value=workspace / 'app'), patch.object(cp, 'default_pack_root', return_value=workspace / 'installed'), patch.dict(os.environ, {'SUMMIT_PACK_PATH': ''}), patch.object(cp, '_candidates', return_value=[]) as candidates:
            self.assertEqual(cp.discover_packs(), [])
        roots = [call.args[0] for call in candidates.call_args_list]
        self.assertIn(workspace / 'sfp_content_packs' / 'packs', roots)
        self.assertIn(workspace / 'sfp-content-packs' / 'packs', roots)

    def test_this_checkout_finds_the_pack_checkout_beside_it(self):
        import appinfo
        checkout = Path(__file__).resolve().parents[1]
        self.assertEqual(appinfo.bundle_root(), checkout)
        with patch.dict(os.environ, {'SUMMIT_PACK_PATH': ''}), patch.object(cp, '_candidates', return_value=[]) as candidates:
            cp.discover_packs()
        roots = [call.args[0] for call in candidates.call_args_list]
        self.assertIn(checkout.parent / 'sfp-content-packs' / 'packs', roots)

    def test_explicit_sources_do_not_include_sibling_checkouts(self):
        root = Path('/explicit-test-packs')
        with patch.object(cp, '_candidates', return_value=[]) as candidates:
            self.assertEqual(cp.discover_packs(root=root, paths=[]), [])
        candidates.assert_called_once_with(root)


if __name__ == '__main__':
    unittest.main()
