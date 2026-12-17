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
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from pytz import timezone
from sqlalchemy.ext.asyncio import AsyncSession

import config
from app.model.db import (
    IDXIssueRedeem,
    IDXIssueRedeemEventType,
    IDXIssueRedeemSortItem,
    Token,
    TokenStatus,
    TokenType,
    TokenVersion,
)
from app.model.schema.base import SortOrder, ValueOperator
from app.model.schema.token import IssueRedeemSortItem, ListIssueRedeemHistoryQuery

local_tz = timezone(config.TZ)


class TestAppRoutersShareTokensTokenAddressRedeemGET:
    # target API endpoint
    base_url = "/share/tokens/{}/redeem"

    test_token_address = "test_token_address"
    test_other_token_address = "test_other_token_address"

    test_event_type = "Issue"
    test_transaction_hash = "test_transaction_hash"
    test_issuer_address = "test_issuer_address"
    test_locked_address = "test_from_address"
    test_target_address = "test_to_address"

    test_amount = [10, 20, 30]

    test_block_timestamp = [
        datetime.strptime("2022/01/02 15:20:30", "%Y/%m/%d %H:%M:%S"),  # JST 2022/01/03
        datetime.strptime("2022/01/01 15:20:30", "%Y/%m/%d %H:%M:%S"),  # JST 2022/01/02
        datetime.strptime("2022/01/02 00:20:30", "%Y/%m/%d %H:%M:%S"),  # JST 2022/01/02
    ]
    test_block_timestamp_str = [
        "2022-01-03T00:20:30+09:00",
        "2022-01-02T00:20:30+09:00",
        "2022-01-02T09:20:30+09:00",
    ]

    ###########################################################################
    # Normal Case
    ###########################################################################

    # Normal_1
    # 0 record
    @pytest.mark.asyncio
    async def test_normal_1(self, async_client: AsyncClient, async_db: AsyncSession):
        # prepare data: Token
        _token = Token()
        _token.type = TokenType.IBET_SHARE
        _token.tx_hash = self.test_transaction_hash
        _token.issuer_address = self.test_issuer_address
        _token.token_address = self.test_token_address
        _token.abi = {}
        _token.version = TokenVersion.V_25_09
        async_db.add(_token)

        # prepare data: IDXIssueRedeem
        _record = IDXIssueRedeem()
        _record.event_type = IDXIssueRedeemEventType.REDEEM
        _record.transaction_hash = self.test_transaction_hash
        _record.token_address = self.test_other_token_address  # other token
        _record.locked_address = self.test_locked_address
        _record.target_address = self.test_target_address
        _record.amount = self.test_amount[0]
        _record.block_timestamp = self.test_block_timestamp[0]
        async_db.add(_record)

        await async_db.commit()

        # request target API
        resp = await async_client.get(self.base_url.format(self.test_token_address))

        # assertion
        assert resp.status_code == 200
        assert resp.json() == {
            "result_set": {"count": 0, "offset": None, "limit": None, "total": 0},
            "history": [],
        }

    # Normal_2
    # multiple records
    @pytest.mark.asyncio
    async def test_normal_2(self, async_client: AsyncClient, async_db: AsyncSession):
        # prepare data: Token
        _token = Token()
        _token.type = TokenType.IBET_SHARE
        _token.tx_hash = self.test_transaction_hash
        _token.issuer_address = self.test_issuer_address
        _token.token_address = self.test_token_address
        _token.abi = {}
        _token.version = TokenVersion.V_25_09
        async_db.add(_token)

        # prepare data: IDXIssueRedeem
        _record = IDXIssueRedeem()
        _record.event_type = IDXIssueRedeemEventType.REDEEM
        _record.transaction_hash = self.test_transaction_hash
        _record.token_address = self.test_token_address
        _record.locked_address = self.test_locked_address
        _record.target_address = self.test_target_address
        _record.amount = self.test_amount[0]
        _record.block_timestamp = self.test_block_timestamp[0]
        async_db.add(_record)

        _record = IDXIssueRedeem()
        _record.event_type = IDXIssueRedeemEventType.REDEEM
        _record.transaction_hash = self.test_transaction_hash
        _record.token_address = self.test_token_address
        _record.locked_address = self.test_locked_address
        _record.target_address = self.test_target_address
        _record.amount = self.test_amount[1]
        _record.block_timestamp = self.test_block_timestamp[1]
        async_db.add(_record)

        _record = IDXIssueRedeem()
        _record.event_type = IDXIssueRedeemEventType.REDEEM
        _record.transaction_hash = self.test_transaction_hash
        _record.token_address = self.test_token_address
        _record.locked_address = self.test_locked_address
        _record.target_address = self.test_target_address
        _record.amount = self.test_amount[2]
        _record.block_timestamp = self.test_block_timestamp[2]
        async_db.add(_record)

        await async_db.commit()

        # request target API
        resp = await async_client.get(self.base_url.format(self.test_token_address))

        # assertion
        assert resp.status_code == 200
        assert resp.json() == {
            "result_set": {"count": 3, "offset": None, "limit": None, "total": 3},
            "history": [
                {
                    "transaction_hash": self.test_transaction_hash,
                    "token_address": self.test_token_address,
                    "locked_address": self.test_locked_address,
                    "target_address": self.test_target_address,
                    "target_address_personal_information": None,
                    "amount": self.test_amount[0],
                    "block_timestamp": self.test_block_timestamp_str[0],
                },
                {
                    "transaction_hash": self.test_transaction_hash,
                    "token_address": self.test_token_address,
                    "locked_address": self.test_locked_address,
                    "target_address": self.test_target_address,
                    "target_address_personal_information": None,
                    "amount": self.test_amount[2],
                    "block_timestamp": self.test_block_timestamp_str[2],
                },
                {
                    "transaction_hash": self.test_transaction_hash,
                    "token_address": self.test_token_address,
                    "locked_address": self.test_locked_address,
                    "target_address": self.test_target_address,
                    "target_address_personal_information": None,
                    "amount": self.test_amount[1],
                    "block_timestamp": self.test_block_timestamp_str[1],
                },
            ],
        }

    # Normal_3
    # sort
    @pytest.mark.asyncio
    async def test_normal_3(self, async_client: AsyncClient, async_db: AsyncSession):
        # prepare data: Token
        _token = Token()
        _token.type = TokenType.IBET_SHARE
        _token.tx_hash = self.test_transaction_hash
        _token.issuer_address = self.test_issuer_address
        _token.token_address = self.test_token_address
        _token.abi = {}
        _token.version = TokenVersion.V_25_09
        async_db.add(_token)

        # prepare data: IDXIssueRedeem
        _record = IDXIssueRedeem()
        _record.event_type = IDXIssueRedeemEventType.REDEEM
        _record.transaction_hash = self.test_transaction_hash
        _record.token_address = self.test_token_address
        _record.locked_address = self.test_locked_address
        _record.target_address = self.test_target_address
        _record.amount = self.test_amount[0]
        _record.block_timestamp = self.test_block_timestamp[0]
        async_db.add(_record)

        _record = IDXIssueRedeem()
        _record.event_type = IDXIssueRedeemEventType.REDEEM
        _record.transaction_hash = self.test_transaction_hash
        _record.token_address = self.test_token_address
        _record.locked_address = self.test_locked_address
        _record.target_address = self.test_target_address
        _record.amount = self.test_amount[1]
        _record.block_timestamp = self.test_block_timestamp[1]
        async_db.add(_record)

        _record = IDXIssueRedeem()
        _record.event_type = IDXIssueRedeemEventType.REDEEM
        _record.transaction_hash = self.test_transaction_hash
        _record.token_address = self.test_token_address
        _record.locked_address = self.test_locked_address
        _record.target_address = self.test_target_address
        _record.amount = self.test_amount[2]
        _record.block_timestamp = self.test_block_timestamp[2]
        async_db.add(_record)

        await async_db.commit()

        # request target API
        resp = await async_client.get(
            self.base_url.format(self.test_token_address),
            params={
                "sort_item": IDXIssueRedeemSortItem.BLOCK_TIMESTAMP.value,
                "sort_order": 0,
            },
        )

        # assertion
        assert resp.status_code == 200
        assert resp.json() == {
            "result_set": {"count": 3, "offset": None, "limit": None, "total": 3},
            "history": [
                {
                    "transaction_hash": self.test_transaction_hash,
                    "token_address": self.test_token_address,
                    "locked_address": self.test_locked_address,
                    "target_address": self.test_target_address,
                    "target_address_personal_information": None,
                    "amount": self.test_amount[1],
                    "block_timestamp": self.test_block_timestamp_str[1],
                },
                {
                    "transaction_hash": self.test_transaction_hash,
                    "token_address": self.test_token_address,
                    "locked_address": self.test_locked_address,
                    "target_address": self.test_target_address,
                    "target_address_personal_information": None,
                    "amount": self.test_amount[2],
                    "block_timestamp": self.test_block_timestamp_str[2],
                },
                {
                    "transaction_hash": self.test_transaction_hash,
                    "token_address": self.test_token_address,
                    "locked_address": self.test_locked_address,
                    "target_address": self.test_target_address,
                    "target_address_personal_information": None,
                    "amount": self.test_amount[0],
                    "block_timestamp": self.test_block_timestamp_str[0],
                },
            ],
        }

    # Normal_4
    # pagination
    @pytest.mark.asyncio
    async def test_normal_4(self, async_client: AsyncClient, async_db: AsyncSession):
        # prepare data: Token
        _token = Token()
        _token.type = TokenType.IBET_SHARE
        _token.tx_hash = self.test_transaction_hash
        _token.issuer_address = self.test_issuer_address
        _token.token_address = self.test_token_address
        _token.abi = {}
        _token.version = TokenVersion.V_25_09
        async_db.add(_token)

        # prepare data: IDXIssueRedeem
        _record = IDXIssueRedeem()
        _record.event_type = IDXIssueRedeemEventType.REDEEM
        _record.transaction_hash = self.test_transaction_hash
        _record.token_address = self.test_token_address
        _record.locked_address = self.test_locked_address
        _record.target_address = self.test_target_address
        _record.amount = self.test_amount[0]
        _record.block_timestamp = self.test_block_timestamp[0]
        async_db.add(_record)

        _record = IDXIssueRedeem()
        _record.event_type = IDXIssueRedeemEventType.REDEEM
        _record.transaction_hash = self.test_transaction_hash
        _record.token_address = self.test_token_address
        _record.locked_address = self.test_locked_address
        _record.target_address = self.test_target_address
        _record.amount = self.test_amount[1]
        _record.block_timestamp = self.test_block_timestamp[1]
        async_db.add(_record)

        _record = IDXIssueRedeem()
        _record.event_type = IDXIssueRedeemEventType.REDEEM
        _record.transaction_hash = self.test_transaction_hash
        _record.token_address = self.test_token_address
        _record.locked_address = self.test_locked_address
        _record.target_address = self.test_target_address
        _record.amount = self.test_amount[2]
        _record.block_timestamp = self.test_block_timestamp[2]
        async_db.add(_record)

        await async_db.commit()

        # request target API
        resp = await async_client.get(
            self.base_url.format(self.test_token_address),
            params={"offset": 1, "limit": 1},
        )

        # assertion
        assert resp.status_code == 200
        assert resp.json() == {
            "result_set": {"count": 3, "offset": 1, "limit": 1, "total": 3},
            "history": [
                {
                    "transaction_hash": self.test_transaction_hash,
                    "token_address": self.test_token_address,
                    "locked_address": self.test_locked_address,
                    "target_address": self.test_target_address,
                    "target_address_personal_information": None,
                    "amount": self.test_amount[2],
                    "block_timestamp": self.test_block_timestamp_str[2],
                }
            ],
        }

    # Normal_5
    # Pagination with same block_timestamp
    @pytest.mark.asyncio
    async def test_normal_5(self, async_client: AsyncClient, async_db: AsyncSession):
        # prepare data: Token
        _token = Token()
        _token.type = TokenType.IBET_SHARE
        _token.tx_hash = self.test_transaction_hash
        _token.issuer_address = self.test_issuer_address
        _token.token_address = self.test_token_address
        _token.abi = {}
        _token.version = TokenVersion.V_25_09
        async_db.add(_token)

        for amount in self.test_amount:
            _record = IDXIssueRedeem()
            _record.event_type = IDXIssueRedeemEventType.REDEEM
            _record.transaction_hash = self.test_transaction_hash
            _record.token_address = self.test_token_address
            _record.locked_address = self.test_locked_address
            _record.target_address = self.test_target_address
            _record.amount = amount
            _record.block_timestamp = self.test_block_timestamp[0]
            async_db.add(_record)

        await async_db.commit()

        returned_amounts: list[int] = []
        for offset in range(0, 3):
            resp = await async_client.get(
                self.base_url.format(self.test_token_address),
                params={
                    "sort_item": IDXIssueRedeemSortItem.BLOCK_TIMESTAMP.value,
                    "sort_order": 0,
                    "offset": offset,
                    "limit": 1,
                },
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["result_set"] == {
                "count": 3,
                "offset": offset,
                "limit": 1,
                "total": 3,
            }
            returned_amounts.append(body["history"][0]["amount"])

        assert returned_amounts == [10, 20, 30]

    # Normal_6
    # Pass HTTP query parameters and the redemption event type to the history query
    @pytest.mark.asyncio
    async def test_normal_6(
        self,
        async_client: AsyncClient,
        async_db: AsyncSession,
        monkeypatch: pytest.MonkeyPatch,
    ):
        # prepare data: Token
        _token = Token()
        _token.type = TokenType.IBET_SHARE
        _token.tx_hash = self.test_transaction_hash
        _token.issuer_address = self.test_issuer_address
        _token.token_address = self.test_token_address
        _token.abi = {}
        _token.version = TokenVersion.V_25_09
        async_db.add(_token)
        await async_db.commit()

        history_record = {
            "transaction_hash": self.test_transaction_hash,
            "token_address": self.test_token_address,
            "locked_address": self.test_locked_address,
            "target_address": self.test_target_address,
            "target_address_personal_information": {
                "key_manager": "SELF",
                "name": "Alice",
                "postal_code": "1000001",
                "address": "Test address",
                "email": "holder@example.com",
                "birth": "19900101",
                "is_corporate": False,
                "tax_category": 0,
            },
            "amount": 10,
            "block_timestamp": self.test_block_timestamp_str[0],
        }
        result_set = {"count": 2, "offset": 1, "limit": 1, "total": 3}
        mock_query = AsyncMock(
            return_value={"result_set": result_set, "history": [history_record]}
        )
        monkeypatch.setattr(
            "app.routers.issuer.share.query_issue_redeem_history", mock_query
        )

        # request target API
        resp = await async_client.get(
            self.base_url.format(self.test_token_address),
            params={
                "block_timestamp_from": "2022-01-01T00:00:00Z",
                "block_timestamp_to": "2022-01-03T00:00:00Z",
                "target_address_name": "Alice",
                "target_address": self.test_target_address,
                "amount": 10,
                "amount_operator": 1,
                "sort_item": "target_address_name",
                "sort_order": 0,
                "limit": 1,
                "offset": 1,
            },
        )

        # assertion
        assert resp.status_code == 200
        assert resp.json() == {"result_set": result_set, "history": [history_record]}
        mock_query.assert_awaited_once_with(
            async_db,
            self.test_token_address,
            self.test_issuer_address,
            IDXIssueRedeemEventType.REDEEM,
            ListIssueRedeemHistoryQuery(
                block_timestamp_from=datetime(2022, 1, 1, tzinfo=UTC),
                block_timestamp_to=datetime(2022, 1, 3, tzinfo=UTC),
                target_address_name="Alice",
                target_address=self.test_target_address,
                amount=10,
                amount_operator=ValueOperator.GTE,
                sort_item=IssueRedeemSortItem.TARGET_ADDRESS_NAME,
                sort_order=SortOrder.ASC,
                limit=1,
                offset=1,
            ),
        )

    ###########################################################################
    # Error Case
    ###########################################################################

    # Error_1
    # NotFound
    @pytest.mark.asyncio
    async def test_error_1(self, async_client: AsyncClient, async_db: AsyncSession):
        # request target API
        resp = await async_client.get(self.base_url.format(self.test_token_address))

        # assertion
        assert resp.status_code == 404
        assert resp.json() == {
            "meta": {"code": 1, "title": "NotFound"},
            "detail": "token not found",
        }

    # Error_2
    # InvalidParameterError
    # this token is temporarily unavailable
    @pytest.mark.asyncio
    async def test_error_2(self, async_client: AsyncClient, async_db: AsyncSession):
        # prepare data: Token
        _token = Token()
        _token.type = TokenType.IBET_SHARE
        _token.tx_hash = self.test_transaction_hash
        _token.issuer_address = self.test_issuer_address
        _token.token_address = self.test_token_address
        _token.abi = {}
        _token.token_status = TokenStatus.PENDING
        _token.version = TokenVersion.V_25_09
        async_db.add(_token)

        await async_db.commit()

        # request target API
        resp = await async_client.get(self.base_url.format(self.test_token_address))

        # assertion
        assert resp.status_code == 400
        assert resp.json() == {
            "meta": {"code": 1, "title": "InvalidParameterError"},
            "detail": "this token is temporarily unavailable",
        }

    # Error_3
    # RequestValidationError
    # sort_item
    @pytest.mark.asyncio
    async def test_error_3(self, async_client: AsyncClient, async_db: AsyncSession):
        # request target API
        resp = await async_client.get(
            self.base_url.format(self.test_token_address),
            params={"sort_item": "block_timestamp12345"},
        )

        # assertion
        assert resp.status_code == 422
        assert resp.json() == {
            "meta": {"code": 1, "title": "RequestValidationError"},
            "detail": [
                {
                    "ctx": {
                        "expected": "'block_timestamp', 'locked_address', "
                        "'target_address', 'amount' or 'target_address_name'"
                    },
                    "input": "block_timestamp12345",
                    "loc": ["query", "sort_item"],
                    "msg": "Input should be 'block_timestamp', 'locked_address', "
                    "'target_address', 'amount' or 'target_address_name'",
                    "type": "enum",
                }
            ],
        }

    # Error_4_1
    # RequestValidationError
    # sort_order(min)
    @pytest.mark.asyncio
    async def test_error_4_1(self, async_client: AsyncClient, async_db: AsyncSession):
        # request target API
        resp = await async_client.get(
            self.base_url.format(self.test_token_address), params={"sort_order": -1}
        )

        # assertion
        assert resp.status_code == 422
        assert resp.json() == {
            "meta": {"code": 1, "title": "RequestValidationError"},
            "detail": [
                {
                    "ctx": {"expected": "0 or 1"},
                    "input": "-1",
                    "loc": ["query", "sort_order"],
                    "msg": "Input should be 0 or 1",
                    "type": "enum",
                }
            ],
        }

    # Error_4_2
    # RequestValidationError
    # sort_order(max)
    @pytest.mark.asyncio
    async def test_error_4_2(self, async_client: AsyncClient, async_db: AsyncSession):
        # request target API
        resp = await async_client.get(
            self.base_url.format(self.test_token_address), params={"sort_order": 2}
        )

        # assertion
        assert resp.status_code == 422
        assert resp.json() == {
            "meta": {"code": 1, "title": "RequestValidationError"},
            "detail": [
                {
                    "ctx": {"expected": "0 or 1"},
                    "input": "2",
                    "loc": ["query", "sort_order"],
                    "msg": "Input should be 0 or 1",
                    "type": "enum",
                }
            ],
        }
