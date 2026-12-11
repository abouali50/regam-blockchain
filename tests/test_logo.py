"""The official logo travels inside the pages a node serves. Author: Aziz Mernissi."""
import base64

from regam.logo import LOGO_DATA_URI
from regam.wallet_page import WALLET_HEADERS, wallet_page
from regam.webpage import STATUS_PAGE


def test_le_logo_est_une_image_jpeg_incluse():
    prefixe = "data:image/jpeg;base64,"
    assert LOGO_DATA_URI.startswith(prefixe)
    image = base64.b64decode(LOGO_DATA_URI[len(prefixe):], validate=True)
    assert image[:3] == b"\xff\xd8\xff" and len(image) < 12_000


def test_les_deux_pages_affichent_le_logo_sans_fichier_externe():
    for page in (STATUS_PAGE, wallet_page(7342)):
        assert "__LOGO__" not in page
        assert page.count(LOGO_DATA_URI) == 2          # tab icon and header
        assert "http://" not in page.split("<script")[0]
    assert "img-src data:" in WALLET_HEADERS
