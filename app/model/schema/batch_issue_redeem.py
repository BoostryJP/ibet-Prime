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

from enum import IntEnum, StrEnum
from typing import List

from pydantic import BaseModel, ConfigDict, Field

from .base import BasePaginationQuery, ResultSet, SortOrder, TokenType, ValueOperator
from .personal_info import PersonalInfo


############################
# REQUEST
############################
class BatchIssueRedeemRecordStatus(IntEnum):
    PENDING = 0
    SUCCEEDED = 1
    FAILED = 2


class BatchIssueRedeemSortItem(StrEnum):
    ACCOUNT_NAME = "account_name"
    ACCOUNT_ADDRESS = "account_address"
    AMOUNT = "amount"
    STATUS = "status"


class GetBatchIssueRedeemQuery(BasePaginationQuery):
    account_name: str | None = Field(
        None, description="Partial match on personal_information.name"
    )
    account_address: str | None = Field(
        None, description="Partial match on the account address"
    )
    amount: int | None = Field(None, ge=0, le=2**63 - 1, description="Amount")
    amount_operator: ValueOperator = Field(
        ValueOperator.EQUAL,
        description="Amount comparison (0: equal, 1: greater than or equal, 2: less than or equal). Requires amount to apply.",
    )
    status: BatchIssueRedeemRecordStatus | None = Field(
        None, description="Item status (0: pending, 1: succeeded, 2: failed)"
    )
    sort_item: BatchIssueRedeemSortItem | None = Field(
        None,
        description="Sort item. Records without a name appear last when sorting by name.",
    )
    sort_order: SortOrder = Field(SortOrder.DESC, description=SortOrder.__doc__)


############################
# RESPONSE
############################
class BatchIssueRedeemUpload(BaseModel):
    """Batch issue/redeem Upload"""

    batch_id: str = Field(description="UUID v4 required")
    issuer_address: str
    token_type: TokenType
    token_address: str
    processed: bool
    created: str
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "batch_id": "cfd83622-34dc-4efe-a68b-2cc275d3d824",
                    "issuer_address": "0x0000000000000000000000000000000000000000",
                    "token_type": "Bond",
                    "token_address": "0x0000000000000000000000000000000000000000",
                    "processed": True,
                    "created": "2022-09-02T19:49:33.370874+09:00",
                }
            ]
        }
    )


class ListBatchIssueRedeemUploadResponse(BaseModel):
    """List All Batch issue/redeem Upload(RESPONSE)"""

    result_set: ResultSet
    uploads: List[BatchIssueRedeemUpload]


class GetBatchIssueRedeemResult(BaseModel):
    """Result of Creating Batch issue/redeem schema (RESPONSE)"""

    account_address: str
    amount: int
    status: int
    personal_information: PersonalInfo


class BatchIssueRedeemUploadWithResult(BaseModel):
    """Batch issue/redeem Upload"""

    batch_id: str = Field(description="UUID v4 required")
    issuer_address: str
    token_type: TokenType
    token_address: str
    processed: bool
    created: str
    results: List[GetBatchIssueRedeemResult]
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "batch_id": "cfd83622-34dc-4efe-a68b-2cc275d3d824",
                    "issuer_address": "0x0000000000000000000000000000000000000000",
                    "token_type": "Bond",
                    "token_address": "0x0000000000000000000000000000000000000000",
                    "processed": True,
                    "created": "2022-09-02T19:49:33.370874+09:00",
                    "results": [
                        {
                            "account_address": "string",
                            "amount": 0,
                            "status": 0,
                            "personal_information": {
                                "key_manager": "string",
                                "name": "string",
                                "postal_code": "string",
                                "address": "string",
                                "email": "string",
                                "birth": "string",
                                "is_corporate": True,
                                "tax_category": 0,
                            },
                        }
                    ],
                }
            ]
        }
    )


class ListBatchIssueRedeemUploadResponseWithResult(BaseModel):
    """List All Batch issue/redeem Upload(RESPONSE)"""

    result_set: ResultSet
    uploads: List[BatchIssueRedeemUploadWithResult]


class BatchIssueRedeemUploadIdResponse(BaseModel):
    """Batch issue/redeem upload id (RESPONSE)"""

    batch_id: str


class GetBatchIssueRedeemResponse(BaseModel):
    """Get Batch issue/redeem upload schema (RESPONSE)"""

    processed: bool
    created: str | None
    result_set: ResultSet
    results: List[GetBatchIssueRedeemResult]
