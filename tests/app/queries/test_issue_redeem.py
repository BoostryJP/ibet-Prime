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

from datetime import UTC, datetime

import pytest
from pytz import timezone
from sqlalchemy.ext.asyncio import AsyncSession

import config
from app.model.db import (
    IDXIssueRedeem,
    IDXIssueRedeemEventType,
    IDXPersonalInfo,
    PersonalInfoDataSource,
)
from app.model.schema.token import ListIssueRedeemHistoryQuery
from app.queries.issue_redeem import query_issue_redeem_history


class TestQueryIssueRedeemHistory:
    issuer = "0x" + "1" * 40
    other_issuer = "0x" + "2" * 40
    token = "0x" + "3" * 40
    other_token = "0x" + "4" * 40
    target_a = "0x" + "5" * 40
    target_z = "0x" + "6" * 40
    empty_name = "0x" + "7" * 40
    null_name = "0x" + "8" * 40
    unregistered_target = "0x" + "9" * 40
    personal_information = {
        "key_manager": "SELF",
        "postal_code": "1000001",
        "address": "Test address",
        "email": "holder@example.com",
        "birth": "19900101",
        "is_corporate": False,
        "tax_category": 0,
    }

    async def _prepare_issue_redeem_history_data(
        self,
        async_db: AsyncSession,
        event_type: IDXIssueRedeemEventType = IDXIssueRedeemEventType.REDEEM,
    ) -> None:
        # prepare data: IDXPersonalInfo
        for issuer, target, name in (
            (self.issuer, self.target_a, "A名%_"),
            (self.other_issuer, self.target_a, "Other issuer name"),
            (self.issuer, self.target_z, "Z名XY"),
            (self.issuer, self.empty_name, ""),
            (self.issuer, self.null_name, None),
            (self.other_issuer, self.unregistered_target, "Other issuer only"),
        ):
            personal_info = IDXPersonalInfo()
            personal_info.issuer_address = issuer
            personal_info.account_address = target
            personal_info.data_source = PersonalInfoDataSource.ON_CHAIN
            personal_info.personal_info = {**self.personal_information, "name": name}
            async_db.add(personal_info)

        # prepare data: IDXIssueRedeem
        other_event_type = (
            IDXIssueRedeemEventType.ISSUE
            if event_type == IDXIssueRedeemEventType.REDEEM
            else IDXIssueRedeemEventType.REDEEM
        )
        for token, event, target, amount, day in (
            (self.token, event_type, self.target_a, 0, 1),
            (self.token, event_type, self.target_a, 20, 2),
            (self.token, event_type, self.target_a, 30, 2),
            (self.token, event_type, self.target_z, 40, 3),
            (self.token, event_type, self.empty_name, 50, 3),
            (self.token, event_type, self.null_name, 60, 3),
            (self.token, event_type, self.unregistered_target, 70, 3),
            (self.token, other_event_type, self.target_a, 90, 2),
            (self.other_token, event_type, self.target_a, 99, 2),
        ):
            record = IDXIssueRedeem()
            record.event_type = event
            record.transaction_hash = f"transaction_{amount}"
            record.token_address = token
            record.locked_address = self.issuer
            record.target_address = target
            record.amount = amount
            record.block_timestamp = datetime(2022, 1, day)
            async_db.add(record)

        await async_db.commit()

    ###########################################################################
    # Normal Case
    ###########################################################################

    # <Normal_1>
    # Combined filters, sorting, and pagination within the token and event scope
    @pytest.mark.asyncio
    @pytest.mark.parametrize("event_type", list(IDXIssueRedeemEventType))
    async def test_normal_1(
        self, async_db: AsyncSession, event_type: IDXIssueRedeemEventType
    ):
        # prepare data
        await self._prepare_issue_redeem_history_data(async_db, event_type)
        params = {
            "block_timestamp_from": "2022-01-01T00:00:00Z",
            "block_timestamp_to": "2022-01-02T09:00:00+09:00",
            "target_address_name": "名%_",
            "target_address": self.target_a,
            "amount": 20,
            "amount_operator": 1,
            "sort_item": "target_address_name",
            "offset": 1,
            "limit": 1,
        }

        # request redemption history
        page = await query_issue_redeem_history(
            async_db,
            self.token,
            self.issuer,
            event_type,
            ListIssueRedeemHistoryQuery.model_validate(params),
        )

        # assertion
        assert page["result_set"] == {"total": 7, "count": 2, "offset": 1, "limit": 1}
        [record] = page["history"]
        assert record["amount"] == 20
        assert record["target_address_personal_information"] == {
            **self.personal_information,
            "name": "A名%_",
        }

    # <Normal_2>
    # Ascending and descending sort with equal, empty, and missing names
    @pytest.mark.asyncio
    async def test_normal_2(self, async_db: AsyncSession):
        # prepare data
        await self._prepare_issue_redeem_history_data(async_db)

        for order, expected in (
            (0, [30, 20, 0, 40, 70, 60, 50]),
            (1, [40, 30, 20, 0, 70, 60, 50]),
        ):
            # request redemption history
            page = await query_issue_redeem_history(
                async_db,
                self.token,
                self.issuer,
                IDXIssueRedeemEventType.REDEEM,
                ListIssueRedeemHistoryQuery.model_validate(
                    {"sort_item": "target_address_name", "sort_order": order}
                ),
            )

            # assertion
            assert [record["amount"] for record in page["history"]] == expected
            assert [
                record["target_address_personal_information"]
                for record in page["history"][-3:]
            ] == [
                None,
                {**self.personal_information, "name": None},
                {**self.personal_information, "name": ""},
            ]

    # <Normal_3>
    # Issuer scope and literal wildcard characters in name filters
    @pytest.mark.asyncio
    async def test_normal_3(self, async_db: AsyncSession):
        # prepare data
        await self._prepare_issue_redeem_history_data(async_db)
        cases: tuple[tuple[str | None, str, list[int]], ...] = (
            (self.issuer, "名%_", [30, 20, 0]),
            (self.issuer, "Z名%", []),
            (self.issuer, "Z名_", []),
            (self.issuer, "Other issuer", []),
            (self.other_issuer, "Other issuer", [70, 30, 20, 0]),
            (None, "名%_", []),
        )

        for issuer, name, expected in cases:
            # request redemption history
            page = await query_issue_redeem_history(
                async_db,
                self.token,
                issuer,
                IDXIssueRedeemEventType.REDEEM,
                ListIssueRedeemHistoryQuery(target_address_name=name),
            )

            # assertion
            assert page["result_set"] == {
                "total": 7,
                "count": len(expected),
                "offset": None,
                "limit": None,
            }
            assert [record["amount"] for record in page["history"]] == expected

    # <Normal_4>
    # Empty results for a filter, an offset beyond the records, and a zero limit
    @pytest.mark.asyncio
    async def test_normal_4(self, async_db: AsyncSession):
        # prepare data
        await self._prepare_issue_redeem_history_data(async_db)

        for params, count in (
            ({"amount": 999}, 0),
            ({"offset": 7}, 7),
            ({"limit": 0}, 7),
        ):
            # request redemption history
            page = await query_issue_redeem_history(
                async_db,
                self.token,
                self.issuer,
                IDXIssueRedeemEventType.REDEEM,
                ListIssueRedeemHistoryQuery.model_validate(params),
            )

            # assertion
            assert page == {
                "result_set": {
                    "total": 7,
                    "count": count,
                    "offset": params.get("offset"),
                    "limit": params.get("limit"),
                },
                "history": [],
            }

    # <Normal_5>
    # Block timestamp, target address, and amount filters
    @pytest.mark.asyncio
    async def test_normal_5(self, async_db: AsyncSession):
        # prepare data
        await self._prepare_issue_redeem_history_data(async_db)
        local_from = (
            datetime(2022, 1, 2, tzinfo=UTC)
            .astimezone(timezone(config.TZ))
            .replace(tzinfo=None)
            .isoformat()
        )

        for params, expected in (
            ({"block_timestamp_from": local_from}, [70, 60, 50, 40, 30, 20]),
            ({"block_timestamp_to": "2022-01-02T01:00:00+01:00"}, [30, 20, 0]),
            ({"target_address": self.target_a}, [30, 20, 0]),
            ({"amount": 0}, [0]),
            ({"amount": 20, "amount_operator": 1}, [70, 60, 50, 40, 30, 20]),
            ({"amount": 20, "amount_operator": 2}, [20, 0]),
            ({"amount_operator": 1}, [70, 60, 50, 40, 30, 20, 0]),
        ):
            # request redemption history
            page = await query_issue_redeem_history(
                async_db,
                self.token,
                self.issuer,
                IDXIssueRedeemEventType.REDEEM,
                ListIssueRedeemHistoryQuery.model_validate(params),
            )

            # assertion
            assert page["result_set"] == {
                "total": 7,
                "count": len(expected),
                "offset": None,
                "limit": None,
            }
            assert [record["amount"] for record in page["history"]] == expected
