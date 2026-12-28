"""Вымышленные примеры указателя и карты, общие для двух языков демо."""
import json
from pathlib import Path


def add(case: Path, kin, language: str) -> dict:
    en = language == 'en'
    doc = Path(__file__).parent / 'documents' / ('movement-demo.en.txt' if en else 'movement-demo.ru.txt')
    artifact = json.loads(kin(case, 'source', 'add', str(doc), '--title', 'Synthetic movement record' if en else 'Учебная запись о перемещении',
        '--kind', 'document-image', '--group', 'synthetic-movement', '--scan-publication', 'allow', '--json'))['artifact_id']
    def claim(kind, statement):
        return json.loads(kin(case, 'claim', 'add', '--type', kind, '--subject', 'P-0002', '--date', '1912',
                              '--place', 'Lipovsk' if en else 'Липовск', '--statement', statement,
                              '--status', 'single-source', '--sources', artifact, '--json'))['claim_id']
    residence = claim('residence', 'Pyotr lived in Lipovsk in 1912 (fictional).' if en else 'Пётр проживал в Липовске в 1912 году (вымышленный пример).')
    movement = claim('migration', 'Pyotr moved from Klenovka to Lipovsk in 1912 (fictional).' if en else
                     'Пётр переехал из Кленовки в Липовск в 1912 году (вымышленный пример).')
    kin(case, 'update', 'L-0001', 'coordinates=50.0,30.0')
    destination = json.loads(kin(case, 'add', 'places', '--set', 'name='+('Lipovsk' if en else 'Липовск'),
                                 '--set', 'kind=town', '--set', 'coordinates=54.0,39.0', '--json'))['place_id']
    kin(case, 'mention', 'add', '--artifact', artifact, '--name', 'Unlinked participant' if en else 'Непривязанный участник',
        '--role', 'other', '--link-status', 'unlinked')
    return {'map': {'places': {'L-0001': {'precision': 'approximate', 'publication': 'allow'},
                               destination: {'precision': 'approximate', 'publication': 'allow'}},
                    'events': [{'id': 'birth-demo', 'claim': 'C-0001', 'person': 'P-0002', 'place': 'L-0001', 'kind': 'birth'},
                               {'id': 'residence-demo', 'claim': residence, 'person': 'P-0002', 'place': destination, 'kind': 'residence'}],
                    'movements': [{'from': 'birth-demo', 'to': 'residence-demo', 'person': 'P-0002', 'claim': movement}]},
            'document_index': {'locators': {'M-0001': [{'artifact': 'A-0001', 'locator': 'Record 24' if en else 'Акт № 24'}]}}}
