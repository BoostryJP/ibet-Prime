"""
Copyright BOOSTRY Co., Ltd.

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.

You may obtain a copy of the License at
http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing,
software distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

See the License for the specific language governing permissions and
limitations under the License.

SPDX-License-Identifier: Apache-2.0
"""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.model.db import (
    BulkTransfer,
    IDXPersonalInfo,
    PersonalInfoDataSource,
    TokenType,
)
from app.model.schema.bulk_transfer import ListBulkTransferQuery
from app.queries.bulk_transfer import (
    BulkTransferRecordPage,
    query_bulk_transfer_records,
)


@pytest.mark.parametrize(
    "token_type",
    [TokenType.IBET_STRAIGHT_BOND, TokenType.IBET_SHARE],
    ids=["bond", "share"],
)
class TestQueryBulkTransferRecords:
    issuer = "0x" + "1" * 40
    other_issuer = "0x" + "2" * 40
    token = "0x" + "3" * 40
    sender_a = "0x" + "4" * 40
    sender_z = "0x" + "5" * 40
    recipient_a = "0x" + "6" * 40
    recipient_z = "0x" + "7" * 40
    missing_account = "0x" + "8" * 40
    upload_id = "0c961f7d-e1ad-40e5-988b-cca3d6009643"

    async def _prepare_bulk_transfer_data(
        self, async_db: AsyncSession, token_type: TokenType
    ) -> None:
        other_token_type = (
            TokenType.IBET_SHARE
            if token_type == TokenType.IBET_STRAIGHT_BOND
            else TokenType.IBET_STRAIGHT_BOND
        )

        # prepare data: IDXPersonalInfo
        for account, name in (
            (self.sender_a, "A名XY"),
            (self.sender_z, "Z名%_"),
            (self.recipient_a, "A受取"),
            (self.recipient_z, "Z受取"),
            (self.missing_account, None),
        ):
            personal_info = IDXPersonalInfo()
            personal_info.issuer_address = self.issuer
            personal_info.account_address = account
            personal_info.data_source = PersonalInfoDataSource.ON_CHAIN
            personal_info.personal_info = {"name": name}
            async_db.add(personal_info)

        # prepare data: BulkTransfer
        for issuer, kind, sender, recipient, amount, status in (
            (self.issuer, token_type, self.sender_z, self.recipient_a, 20, 0),
            (self.issuer, token_type, self.sender_a, self.recipient_z, 30, 2),
            (self.issuer, token_type, self.sender_z, self.recipient_a, 40, 0),
            (self.issuer, token_type, self.token, self.missing_account, 10, 1),
            (self.issuer, token_type, self.sender_a, self.recipient_z, 20, 2),
            (self.other_issuer, token_type, self.sender_z, self.recipient_a, 99, 0),
            (self.issuer, other_token_type, self.sender_z, self.recipient_a, 99, 0),
        ):
            bulk_transfer = BulkTransfer()
            bulk_transfer.issuer_address = issuer
            bulk_transfer.upload_id = self.upload_id
            bulk_transfer.token_type = kind
            bulk_transfer.token_address = self.token
            bulk_transfer.from_address = sender
            bulk_transfer.to_address = recipient
            bulk_transfer.amount = amount
            bulk_transfer.status = status
            async_db.add(bulk_transfer)

        await async_db.commit()

    ###########################################################################
    # Normal Case
    ###########################################################################

    # <Normal_1>
    # Combined filters, sorting, and pagination
    @pytest.mark.asyncio
    async def test_normal_1(self, async_db: AsyncSession, token_type: TokenType):
        # prepare data
        await self._prepare_bulk_transfer_data(async_db, token_type)

        params = {
            "from_address_name": "名%_",
            "from_address": self.sender_z,
            "to_address_name": "受",
            "to_address": self.recipient_a,
            "amount": 20,
            "amount_operator": 1,
            "status": 0,
            "sort_item": "amount",
            "offset": 1,
            "limit": 1,
        }

        # request bulk transfer records
        page = await query_bulk_transfer_records(
            async_db,
            self.upload_id,
            token_type,
            ListBulkTransferQuery.model_validate(params),
            self.issuer,
        )

        # assertion
        assert page.total == 5
        assert page.count == 2
        [record] = page.records
        assert record["amount"] == 20
        assert record["from_address_personal_information"]["name"] == "Z名%_"
        assert record["to_address_personal_information"]["name"] == "A受取"

    # <Normal_2>
    # Name, address, amount, and status filters
    @pytest.mark.asyncio
    async def test_normal_2(self, async_db: AsyncSession, token_type: TokenType):
        # prepare data
        await self._prepare_bulk_transfer_data(async_db, token_type)

        for params, expected in (
            ({"from_address_name": "名%_"}, [20, 40]),
            ({"to_address_name": "Z受"}, [30, 20]),
            ({"from_address": self.sender_a}, [30, 20]),
            ({"to_address": self.recipient_a}, [20, 40]),
            ({"amount": 0, "amount_operator": 1}, [20, 30, 40, 10, 20]),
            ({"amount": 20}, [20, 20]),
            ({"amount": 20, "amount_operator": 0}, [20, 20]),
            ({"amount": 20, "amount_operator": 2}, [20, 10, 20]),
            ({"amount_operator": 1}, [20, 30, 40, 10, 20]),
            ({"status": 0}, [20, 40]),
        ):
            # request bulk transfer records
            page = await query_bulk_transfer_records(
                async_db,
                self.upload_id,
                token_type,
                ListBulkTransferQuery.model_validate(params),
                self.issuer,
            )

            # assertion
            assert page.total == 5
            assert page.count == len(expected)
            assert [record["amount"] for record in page.records] == expected

    # <Normal_3>
    # Literal wildcard character and query without an issuer
    @pytest.mark.asyncio
    async def test_normal_3(self, async_db: AsyncSession, token_type: TokenType):
        # prepare data
        await self._prepare_bulk_transfer_data(async_db, token_type)

        # request bulk transfer records
        page = await query_bulk_transfer_records(
            async_db,
            self.upload_id,
            token_type,
            ListBulkTransferQuery(from_address_name="%"),
            None,
        )

        # assertion
        assert page.total == 6
        assert page.count == 2
        assert [record["amount"] for record in page.records] == [20, 40]

    # <Normal_4>
    # Ascending and descending sort with equal and missing names
    @pytest.mark.asyncio
    async def test_normal_4(self, async_db: AsyncSession, token_type: TokenType):
        # prepare data
        await self._prepare_bulk_transfer_data(async_db, token_type)

        for item, order, expected in (
            ("from_address_name", 0, [(30, 2), (20, 2), (20, 0), (40, 0), (10, 1)]),
            ("from_address_name", 1, [(20, 0), (40, 0), (30, 2), (20, 2), (10, 1)]),
            ("to_address_name", 0, [(20, 0), (40, 0), (30, 2), (20, 2), (10, 1)]),
            ("to_address_name", 1, [(30, 2), (20, 2), (20, 0), (40, 0), (10, 1)]),
            ("amount", 0, [(10, 1), (20, 0), (20, 2), (30, 2), (40, 0)]),
            ("amount", 1, [(40, 0), (30, 2), (20, 0), (20, 2), (10, 1)]),
            ("status", 0, [(20, 0), (40, 0), (10, 1), (30, 2), (20, 2)]),
            ("status", 1, [(30, 2), (20, 2), (10, 1), (20, 0), (40, 0)]),
        ):
            # request bulk transfer records
            page = await query_bulk_transfer_records(
                async_db,
                self.upload_id,
                token_type,
                ListBulkTransferQuery.model_validate(
                    {"sort_item": item, "sort_order": order}
                ),
                self.issuer,
            )

            # assertion
            assert [
                (record["amount"], record["status"]) for record in page.records
            ] == expected

    # <Normal_5>
    # Empty results for a filter, an offset beyond the records, and a zero limit
    @pytest.mark.asyncio
    async def test_normal_5(self, async_db: AsyncSession, token_type: TokenType):
        # prepare data
        await self._prepare_bulk_transfer_data(async_db, token_type)

        for params, count in (
            ({"amount": 999}, 0),
            ({"offset": 5}, 5),
            ({"limit": 0}, 5),
        ):
            # request bulk transfer records
            page = await query_bulk_transfer_records(
                async_db,
                self.upload_id,
                token_type,
                ListBulkTransferQuery.model_validate(params),
                self.issuer,
            )

            # assertion
            assert page == BulkTransferRecordPage(total=5, count=count, records=[])

    # <Normal_6>
    # No records in the issuer scope
    @pytest.mark.asyncio
    async def test_normal_6(self, async_db: AsyncSession, token_type: TokenType):
        # prepare data
        await self._prepare_bulk_transfer_data(async_db, token_type)

        # request bulk transfer records
        page = await query_bulk_transfer_records(
            async_db,
            self.upload_id,
            token_type,
            ListBulkTransferQuery(),
            self.missing_account,
        )

        # assertion
        assert page == BulkTransferRecordPage(total=0, count=0, records=[])
