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

import json
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from typing import Annotated, Any, List, Optional, Sequence

import pytz
from eth_keyfile.keyfile import decode_keyfile_json
from fastapi import APIRouter, Header, Path, Query, Request
from fastapi.exceptions import HTTPException
from sqlalchemy import (
    Integer,
    Nullable,
    String,
    and_,
    asc,
    case,
    cast,
    column,
    desc,
    distinct,
    func,
    literal,
    literal_column,
    null,
    or_,
    select,
)
from sqlalchemy.orm import aliased, defer
from sqlalchemy.sql.functions import coalesce

import config
from app import log
from app.database import DBAsyncSession
from app.exceptions import (
    AuthorizationError,
    BatchPersonalInfoRegistrationValidationError,
    ContractRevertError,
    InvalidParameterError,
    InvalidUploadErrorDetail,
    MultipleTokenTransferNotAllowedError,
    NonTransferableTokenError,
    OperationNotAllowedStateError,
    OperationNotSupportedVersionError,
    PersonalInfoExceedsSizeLimit,
    RecordErrorDetail,
    SendTransactionError,
    TokenNotExistError,
)
from app.model.db import (
    UTXO,
    Account,
    AvaIbetWSTTx,
    BatchIssueRedeem,
    BatchIssueRedeemProcessingCategory,
    BatchIssueRedeemUpload,
    BatchRegisterPersonalInfo,
    BatchRegisterPersonalInfoUpload,
    BatchRegisterPersonalInfoUploadStatus,
    BulkTransfer,
    BulkTransferUpload,
    EthIbetWSTTx,
    IbetWSTBlockchain,
    IbetWSTTxParamsDeploy,
    IbetWSTTxStatus,
    IbetWSTTxType,
    IbetWSTVersion,
    IDXIssueRedeem,
    IDXIssueRedeemEventType,
    IDXLock,
    IDXLockedPosition,
    IDXPersonalInfo,
    IDXPersonalInfoHistory,
    IDXPosition,
    IDXTransfer,
    IDXTransferApproval,
    IDXTransferApprovalsSortItem,
    IDXUnlock,
    PersonalInfoDataSource as PersonalInfoDataSourceEnum,
    PersonalInfoEventType,
    ScheduledEvents,
    ScheduledEventStatus,
    Token,
    TokenHolderExtraInfo,
    TokenStatus,
    TokenType,
    TokenUpdateOperationCategory,
    TokenUpdateOperationLog,
    TokenVersion,
    TransferApprovalHistory,
    TransferApprovalOperationType,
    UpdateToken,
)
from app.model.ibet import (
    IbetSecurityTokenEscrow,
    IbetStraightBondContract,
    PersonalInfoContract,
    TokenListContract,
)
from app.model.ibet.tx_params.ibet_security_token_escrow import (
    ApproveTransferParams as EscrowApproveTransferParams,
)
from app.model.ibet.tx_params.ibet_straight_bond import (
    AdditionalIssueParams,
    ApproveTransferParams,
    CancelTransferParams,
    ForcedTransferParams,
    RedeemParams,
    UpdateParams,
)
from app.model.schema import (
    BatchIssueRedeemUploadIdResponse,
    BatchRegisterPersonalInfoUploadResponse,
    BulkTransferUploadIdResponse,
    BulkTransferUploadRecordResponse,
    BulkTransferUploadResponse,
    DeleteScheduledEventQuery,
    GetBatchIssueRedeemResponse,
    GetBatchRegisterPersonalInfoResponse,
    HolderCountResponse,
    HolderResponse,
    HoldersResponse,
    IbetStraightBondAdditionalIssue,
    IbetStraightBondBulkTransferRequest,
    IbetStraightBondCreate,
    IbetStraightBondRedeem,
    IbetStraightBondResponse,
    IbetStraightBondScheduledUpdate,
    IbetStraightBondTransfer,
    IbetStraightBondUpdate,
    IssueRedeemHistoryResponse,
    IssueRedeemSortItem,
    IssueTokenResponse,
    ListAdditionalIssuanceHistoryQuery,
    ListAllAdditionalIssueUploadQuery,
    ListAllHoldersQuery,
    ListAllHoldersSortItem,
    ListAllPersonalInfoBatchRegistrationUploadQuery,
    ListAllRedeemUploadQuery,
    ListAllTokenLockEventsQuery,
    ListAllTokenLockEventsResponse,
    ListAllTokenLockEventsSortItem,
    ListBatchIssueRedeemUploadResponse,
    ListBatchIssueRedeemUploadResponseWithResult,
    ListBatchRegisterPersonalInfoUploadResponse,
    ListBulkTransferQuery,
    ListBulkTransferUploadQuery,
    ListRedeemHistoryQuery,
    ListSpecificTokenTransferApprovalHistoryQuery,
    ListTokenHistorySortItem,
    ListTokenOperationLogHistoryQuery,
    ListTokenOperationLogHistoryResponse,
    ListTransferApprovalHistoryQuery,
    ListTransferApprovalHistorySortItem,
    ListTransferHistoryQuery,
    ListTransferHistorySortItem,
    LockEventCategory,
    PersonalInfoDataSource,
    RegisterHolderExtraInfoRequest,
    RegisterPersonalInfoRequest,
    ScheduledEventIdListResponse,
    ScheduledEventIdResponse,
    ScheduledEventResponse,
    TransferApprovalHistoryResponse,
    TransferApprovalsResponse,
    TransferApprovalTokenDetailResponse,
    TransferHistoryResponse,
    UpdateTransferApprovalOperationType,
    UpdateTransferApprovalRequest,
)
from app.model.schema.base import KeyManagerType, ValueOperator
from app.utils.check_utils import (
    address_is_valid_address,
    check_auth,
    eoa_password_is_encrypted_value,
    validate_headers,
)
from app.utils.docs_utils import get_routers_responses
from app.utils.fastapi_utils import json_response
from app.utils.ibet_contract_utils import AsyncContractUtils
from avalanche_config import AVA_MASTER_ACCOUNT_ADDRESS
from eth_config import ETH_MASTER_ACCOUNT_ADDRESS

router = APIRouter(
    prefix="/bond",
    tags=["bond"],
)

LOG = log.get_logger()
local_tz = pytz.timezone(config.TZ)
utc_tz = pytz.timezone("UTC")


def _resolve_ibet_wst_blockchains(
    ibet_wst_blockchains: Sequence[str | IbetWSTBlockchain] | None,
) -> list[IbetWSTBlockchain]:
    blockchains = ibet_wst_blockchains
    if not blockchains:
        blockchains = [IbetWSTBlockchain.ETHEREUM]
    return list(
        dict.fromkeys(
            [IbetWSTBlockchain(str(blockchain)) for blockchain in blockchains]
        )
    )


async def _is_ibet_wst_deploy_in_progress(
    db: DBAsyncSession, tx_id: str | None
) -> bool:
    """
    Check if there is an in-progress IbetWST deployment transaction with the given tx_id
    """

    if tx_id is None:
        return False

    # Check Ethereum IbetWST deployment transaction
    in_progress_cond = or_(
        EthIbetWSTTx.status.in_([IbetWSTTxStatus.PENDING, IbetWSTTxStatus.SENT]),
        and_(
            EthIbetWSTTx.status == IbetWSTTxStatus.SUCCEEDED,
            EthIbetWSTTx.finalized.is_not(True),
        ),
    )
    eth_deploy_tx = (
        await db.scalars(
            select(EthIbetWSTTx)
            .where(
                and_(
                    EthIbetWSTTx.tx_id == tx_id,
                    EthIbetWSTTx.tx_type == IbetWSTTxType.DEPLOY,
                    in_progress_cond,
                )
            )
            .limit(1)
        )
    ).first()
    if eth_deploy_tx is not None:
        return True

    # Check Avalanche IbetWST deployment transaction
    in_progress_cond = or_(
        AvaIbetWSTTx.status.in_([IbetWSTTxStatus.PENDING, IbetWSTTxStatus.SENT]),
        and_(
            AvaIbetWSTTx.status == IbetWSTTxStatus.SUCCEEDED,
            AvaIbetWSTTx.finalized.is_not(True),
        ),
    )
    ava_deploy_tx = (
        await db.scalars(
            select(AvaIbetWSTTx)
            .where(
                and_(
                    AvaIbetWSTTx.tx_id == tx_id,
                    AvaIbetWSTTx.tx_type == IbetWSTTxType.DEPLOY,
                    in_progress_cond,
                )
            )
            .limit(1)
        )
    ).first()
    return ava_deploy_tx is not None


def _decode_private_key(
    keyfile_json: dict[str, Any],
    decrypt_password: str,
) -> bytes:
    return decode_keyfile_json(
        raw_keyfile_json=keyfile_json,
        password=decrypt_password.encode("utf-8"),
    )


# POST: /bond/tokens
@router.post(
    "/tokens",
    operation_id="IssueBondToken",
    response_model=IssueTokenResponse,
    responses=get_routers_responses(AuthorizationError, 422, SendTransactionError),
)
async def issue_bond_token(
    db: DBAsyncSession,
    request: Request,
    token: IbetStraightBondCreate,
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Issue an ibetStraightBond token.

    The request completes after the token is deployed.

    If any update-only field is supplied, initial updates are queued and the returned token status is `PENDING`.
    Otherwise, the returned token status is `SUCCEEDED`.
    Requested IbetWST activation is queued and can be confirmed with the token retrieval endpoint.

    The request must authenticate with an EOA password or auth token.

    Errors:
    - 401 `AuthorizationError` (code 1): authentication fails.
    - 422: the request or a header is invalid.
    - 503 `SendTransactionError` (code 2): token issuance cannot be submitted.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    _account, decrypt_password = await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Get private key
    keyfile_json = _account.keyfile
    private_key = _decode_private_key(keyfile_json, decrypt_password)

    # Deploy
    _symbol = token.symbol if token.symbol is not None else ""
    _redemption_date = (
        token.redemption_date if token.redemption_date is not None else ""
    )
    _redemption_value = (
        token.redemption_value if token.redemption_value is not None else 0
    )
    _redemption_value_currency = (
        token.redemption_value_currency
        if token.redemption_value_currency is not None
        else ""
    )
    _return_date = token.return_date if token.return_date is not None else ""
    _return_amount = token.return_amount if token.return_amount is not None else ""
    arguments = [
        token.name,
        _symbol,
        token.total_supply,
        token.face_value,
        token.face_value_currency,
        _redemption_date,
        _redemption_value,
        _redemption_value_currency,
        _return_date,
        _return_amount,
        token.purpose,
    ]
    try:
        contract_address, abi, tx_hash = await IbetStraightBondContract().create(
            args=arguments, tx_sender=issuer_address, tx_sender_key=private_key
        )
    except SendTransactionError:
        raise SendTransactionError("failed to send transaction")

    # Check need update
    update_items = [
        "interest_rate",
        "interest_payment_date",
        "interest_payment_currency",
        "base_fx_rate",
        "transferable",
        "status",
        "is_offering",
        "is_redeemed",
        "tradable_exchange_contract_address",
        "personal_info_contract_address",
        "require_personal_info_registered",
        "contact_information",
        "privacy_policy",
        "transfer_approval_required",
    ]
    token_dict = token.__dict__
    is_update = False
    for key in update_items:
        item = token_dict.get(key)
        if item is not None:
            is_update = True
            break

    if is_update:
        # Register token for the update batch
        _update_token = UpdateToken()
        _update_token.token_address = contract_address
        _update_token.issuer_address = issuer_address
        _update_token.type = TokenType.IBET_STRAIGHT_BOND
        _update_token.arguments = dict(token_dict)
        _update_token.status = 0  # pending
        _update_token.trigger = "Issue"
        db.add(_update_token)

        token_status = TokenStatus.PENDING
    else:
        # Register token_address token list
        try:
            await TokenListContract(str(config.TOKEN_LIST_CONTRACT_ADDRESS)).register(
                token_address=contract_address,
                token_template=TokenType.IBET_STRAIGHT_BOND,
                tx_sender=issuer_address,
                tx_sender_key=private_key,
            )
        except SendTransactionError, ContractRevertError:
            raise SendTransactionError("failed to register token address token list")

        # Insert initial position data
        _position = IDXPosition()
        _position.token_address = contract_address
        _position.account_address = issuer_address
        _position.balance = token.total_supply
        _position.exchange_balance = 0
        _position.exchange_commitment = 0
        _position.pending_transfer = 0
        db.add(_position)

        # Insert issuer's UTXO data
        block = await AsyncContractUtils.get_block_by_transaction_hash(tx_hash)
        _utxo = UTXO()
        _utxo.transaction_hash = tx_hash
        _utxo.account_address = issuer_address
        _utxo.token_address = contract_address
        _utxo.amount = token.total_supply
        _utxo.block_number = block["number"]  # type: ignore
        _utxo.block_timestamp = datetime.fromtimestamp(
            block["timestamp"],  # type: ignore
            UTC,
        ).replace(tzinfo=None)
        db.add(_utxo)

        token_status = TokenStatus.SUCCEEDED

    # Register token data
    _token = Token()
    _token.type = TokenType.IBET_STRAIGHT_BOND
    _token.tx_hash = tx_hash
    _token.issuer_address = issuer_address
    _token.token_address = contract_address
    _token.abi = abi
    _token.token_status = token_status
    _token.version = TokenVersion.V_25_09
    if token.activate_ibet_wst and token.ibet_wst_name is not None:
        ibet_wst_blockchains = _resolve_ibet_wst_blockchains(token.ibet_wst_blockchains)

        # Activate IbetWST on requested blockchains.
        for ibet_wst_blockchain in ibet_wst_blockchains:
            _token.set_ibet_wst_activated(ibet_wst_blockchain, True)

        _token.ibet_wst_version = IbetWSTVersion.V_1
        _token.ibet_wst_name = token.ibet_wst_name

        tx_id = str(uuid.uuid4())
        _token.ibet_wst_tx_id = tx_id

        # Register Ethereum IbetWST deployment transaction if ethereum is selected.
        if IbetWSTBlockchain.ETHEREUM in ibet_wst_blockchains:
            _ibet_wst_tx = EthIbetWSTTx()
            _ibet_wst_tx.tx_id = tx_id
            _ibet_wst_tx.tx_type = IbetWSTTxType.DEPLOY
            _ibet_wst_tx.version = IbetWSTVersion.V_1
            _ibet_wst_tx.status = IbetWSTTxStatus.PENDING
            _ibet_wst_tx.tx_params = IbetWSTTxParamsDeploy(
                name=token.ibet_wst_name, initial_owner=issuer_address
            )
            assert ETH_MASTER_ACCOUNT_ADDRESS is not None
            _ibet_wst_tx.tx_sender = ETH_MASTER_ACCOUNT_ADDRESS
            db.add(_ibet_wst_tx)

        # Register Avalanche IbetWST deployment transaction if avalanche is selected.
        if IbetWSTBlockchain.AVALANCHE in ibet_wst_blockchains:
            _ibet_wst_tx = AvaIbetWSTTx()
            _ibet_wst_tx.tx_id = tx_id
            _ibet_wst_tx.tx_type = IbetWSTTxType.DEPLOY
            _ibet_wst_tx.version = IbetWSTVersion.V_1
            _ibet_wst_tx.status = IbetWSTTxStatus.PENDING
            _ibet_wst_tx.tx_params = IbetWSTTxParamsDeploy(
                name=token.ibet_wst_name, initial_owner=issuer_address
            )
            assert AVA_MASTER_ACCOUNT_ADDRESS is not None
            _ibet_wst_tx.tx_sender = AVA_MASTER_ACCOUNT_ADDRESS
            db.add(_ibet_wst_tx)

    db.add(_token)

    # Register operation log
    operation_log = TokenUpdateOperationLog()
    operation_log.token_address = contract_address
    operation_log.issuer_address = issuer_address
    operation_log.type = TokenType.IBET_STRAIGHT_BOND
    operation_log.arguments = token.model_dump()
    operation_log.original_contents = None
    operation_log.operation_category = TokenUpdateOperationCategory.ISSUE
    db.add(operation_log)

    await db.commit()

    return json_response(
        {
            "token_address": _token.token_address,
            "token_status": token_status,
            "contract_version": _token.version,
        }
    )


# GET: /bond/tokens
@router.get(
    "/tokens",
    operation_id="ListAllBondTokens",
    response_model=List[IbetStraightBondResponse],
    responses=get_routers_responses(422),
)
async def list_all_bond_tokens(
    db: DBAsyncSession,
    issuer_address: Annotated[Optional[str], Header()] = None,
):
    """List issued bond tokens, with optional issuer filtering.

    Each result includes the current token attributes, token status, contract version, and IbetWST settings.

    Errors:
    - 422: `issuer-address` is present but invalid.
    """

    # Validate Headers
    validate_headers(issuer_address=(issuer_address, address_is_valid_address))

    # Get issued token list
    if issuer_address is None:
        tokens: Sequence[Token] = (
            await db.scalars(
                select(Token)
                .options(defer(Token.abi))
                .where(Token.type == TokenType.IBET_STRAIGHT_BOND)
                .order_by(Token.id)
            )
        ).all()
    else:
        tokens: Sequence[Token] = (
            await db.scalars(
                select(Token)
                .options(defer(Token.abi))
                .where(
                    and_(
                        Token.type == TokenType.IBET_STRAIGHT_BOND,
                        Token.issuer_address == issuer_address,
                    )
                )
                .order_by(Token.id)
            )
        ).all()

    bond_tokens: list[dict[str, Any]] = []
    for token in tokens:
        # Get response data from contract
        bond_token = (
            await IbetStraightBondContract(token.token_address).get()
        ).__dict__
        bond_token.pop("contract_name")

        # Set other response items
        assert token.created is not None
        bond_token["issue_datetime"] = (
            pytz.timezone("UTC")
            .localize(token.created)
            .astimezone(local_tz)
            .isoformat()
        )
        bond_token["token_status"] = token.token_status
        bond_token["contract_version"] = token.version
        bond_token["ibet_wst_version"] = token.ibet_wst_version
        bond_token["ibet_wst_name"] = token.ibet_wst_name
        bond_token["ibet_wst_settings_by_blockchain"] = {
            "activated": token.ibet_wst_activated_by_blockchain,
            "deployed": token.ibet_wst_deployed_by_blockchain,
            "address": token.ibet_wst_address_by_blockchain,
        }

        # NOTE:
        # ibet_wst_activated, ibet_wst_deployed, and ibet_wst_address are set based on the Ethereum blockchain for backward compatibility.
        # These items will be removed in the future.
        bond_token["ibet_wst_activated"] = token.is_ibet_wst_activated(
            IbetWSTBlockchain.ETHEREUM
        )
        bond_token["ibet_wst_deployed"] = token.is_ibet_wst_deployed(
            IbetWSTBlockchain.ETHEREUM
        )
        bond_token["ibet_wst_address"] = token.get_ibet_wst_address(
            IbetWSTBlockchain.ETHEREUM
        )

        bond_tokens.append(bond_token)

    return json_response(bond_tokens)


# GET: /bond/tokens/{token_address}
@router.get(
    "/tokens/{token_address}",
    operation_id="RetrieveBondToken",
    response_model=IbetStraightBondResponse,
    responses=get_routers_responses(InvalidParameterError, 404),
)
async def retrieve_bond_token(
    db: DBAsyncSession, token_address: Annotated[str, Path()]
):
    """Retrieve an issued bond token.

    The response includes current token attributes, token status, contract version, and IbetWST settings.
    Failed tokens are treated as not found.

    Errors:
    - 400 `InvalidParameterError` (code 1): issuance processing is still pending.
    - 404: the token is not present or failed.
    """
    # Get Token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Get response data from contract
    bond_token = (await IbetStraightBondContract(token_address).get()).__dict__
    bond_token.pop("contract_name")

    # Set other response items
    assert _token.created is not None
    bond_token["issue_datetime"] = (
        pytz.timezone("UTC").localize(_token.created).astimezone(local_tz).isoformat()
    )
    bond_token["token_status"] = _token.token_status
    bond_token["contract_version"] = _token.version
    bond_token["ibet_wst_version"] = _token.ibet_wst_version
    bond_token["ibet_wst_name"] = _token.ibet_wst_name
    bond_token["ibet_wst_settings_by_blockchain"] = {
        "activated": _token.ibet_wst_activated_by_blockchain,
        "deployed": _token.ibet_wst_deployed_by_blockchain,
        "address": _token.ibet_wst_address_by_blockchain,
    }

    # NOTE:
    # ibet_wst_activated, ibet_wst_deployed, and ibet_wst_address are set based on the Ethereum blockchain for backward compatibility.
    # These items will be removed in the future.
    bond_token["ibet_wst_activated"] = _token.is_ibet_wst_activated(
        IbetWSTBlockchain.ETHEREUM
    )
    bond_token["ibet_wst_deployed"] = _token.is_ibet_wst_deployed(
        IbetWSTBlockchain.ETHEREUM
    )
    bond_token["ibet_wst_address"] = _token.get_ibet_wst_address(
        IbetWSTBlockchain.ETHEREUM
    )

    return json_response(bond_token)


# POST: /bond/tokens/{token_address}
@router.post(
    "/tokens/{token_address}",
    operation_id="UpdateBondToken",
    response_model=None,
    responses=get_routers_responses(
        InvalidParameterError,
        OperationNotSupportedVersionError,
        OperationNotAllowedStateError,
        AuthorizationError,
        404,
        422,
        SendTransactionError,
    ),
)
async def update_bond_token(
    db: DBAsyncSession,
    request: Request,
    update_data: IbetStraightBondUpdate,
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Update bond token contract attributes.

    The request completes after the token update succeeds.
    Requested IbetWST activation is accepted for later completion and can be confirmed with the token retrieval endpoint.
    Only the authenticated issuer's non-failed token can be updated.

    The token must not be pending, and requested attributes must be supported by its contract version.
    IbetWST activation is ignored for blockchains already activated.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is pending.
    - 400 `OperationNotSupportedVersionError` (code 6): an attribute is unsupported by the token version.
    - 400 `OperationNotAllowedStateError` (code 102): an IbetWST deployment is already in progress.
    - 401 `AuthorizationError` (code 1): authentication fails.
    - 404: the token is not present, failed, or not owned by the authenticated issuer.
    - 422: the request or a header is invalid.
    - 503 `SendTransactionError` (code 2): the update transaction cannot be sent.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    _account, decrypt_password = await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Get private key
    keyfile_json = _account.keyfile
    private_key = _decode_private_key(keyfile_json, decrypt_password)

    # Get Token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Verify that the token version supports the operation
    if _token.version < TokenVersion.V_23_12:
        if (
            update_data.face_value_currency is not None
            or update_data.interest_payment_currency is not None
            or update_data.redemption_value_currency is not None
            or update_data.base_fx_rate is not None
        ):
            raise OperationNotSupportedVersionError(
                f"the operation is not supported in {_token.version}"
            )

    if _token.version < TokenVersion.V_24_06:
        if update_data.require_personal_info_registered is not None:
            raise OperationNotSupportedVersionError(
                f"the operation is not supported in {_token.version}"
            )

    if _token.version < TokenVersion.V_24_09:
        if update_data.redemption_date is not None or update_data.purpose is not None:
            raise OperationNotSupportedVersionError(
                f"the operation is not supported in {_token.version}"
            )

    if _token.version < TokenVersion.V_25_09:
        if update_data.activate_ibet_wst is not None:
            raise OperationNotSupportedVersionError(
                f"the operation is not supported in {_token.version}"
            )

    # Send transaction
    try:
        token_contract = IbetStraightBondContract(token_address)
        original_contents = (await token_contract.get()).__dict__
        tx_params = UpdateParams(
            face_value=update_data.face_value,
            face_value_currency=update_data.face_value_currency,
            purpose=update_data.purpose,
            interest_rate=update_data.interest_rate,
            interest_payment_date=update_data.interest_payment_date,
            interest_payment_currency=update_data.interest_payment_currency,
            redemption_value=update_data.redemption_value,
            redemption_value_currency=update_data.redemption_value_currency,
            redemption_date=update_data.redemption_date,
            base_fx_rate=update_data.base_fx_rate,
            transferable=update_data.transferable,
            status=update_data.status,
            is_offering=update_data.is_offering,
            is_redeemed=update_data.is_redeemed,
            tradable_exchange_contract_address=update_data.tradable_exchange_contract_address,
            personal_info_contract_address=update_data.personal_info_contract_address,
            require_personal_info_registered=update_data.require_personal_info_registered,
            contact_information=update_data.contact_information,
            privacy_policy=update_data.privacy_policy,
            transfer_approval_required=update_data.transfer_approval_required,
            memo=update_data.memo,
        )
        await token_contract.update(
            tx_params=tx_params,
            tx_sender=issuer_address,
            tx_sender_key=private_key,
        )
    except SendTransactionError, ContractRevertError:
        raise SendTransactionError("failed to send transaction")

    # Activate IbetWST
    if update_data.activate_ibet_wst:
        ibet_wst_blockchains = _resolve_ibet_wst_blockchains(
            update_data.ibet_wst_blockchains
        )
        activate_blockchains = [
            blockchain
            for blockchain in ibet_wst_blockchains
            if not _token.is_ibet_wst_activated(blockchain)
        ]
        if len(activate_blockchains) > 0:
            # Check if there is an in-progress IbetWST deployment transaction.
            # If there is, reject the request to prevent conflicts.
            if await _is_ibet_wst_deploy_in_progress(db, _token.ibet_wst_tx_id):
                raise OperationNotAllowedStateError(
                    102,
                    "IbetWST activation is in progress",
                )

            # Activate IbetWST on requested blockchains.
            already_activated = any(
                _token.is_ibet_wst_activated(blockchain)
                for blockchain in IbetWSTBlockchain
            )
            for blockchain in activate_blockchains:
                _token.set_ibet_wst_activated(blockchain, True)

            # Check if IbetWST is already activated on any blockchain.
            # If not, set the IbetWST version and name.
            if not already_activated:
                _token.ibet_wst_version = IbetWSTVersion.V_1
                _token.ibet_wst_name = update_data.ibet_wst_name

            tx_id = str(uuid.uuid4())
            _token.ibet_wst_tx_id = tx_id

            # Register Ethereum IbetWST deployment transaction if ethereum is selected.
            if IbetWSTBlockchain.ETHEREUM in activate_blockchains:
                _ibet_wst_tx = EthIbetWSTTx()
                _ibet_wst_tx.tx_id = tx_id
                _ibet_wst_tx.tx_type = IbetWSTTxType.DEPLOY
                _ibet_wst_tx.version = IbetWSTVersion.V_1
                _ibet_wst_tx.status = IbetWSTTxStatus.PENDING
                assert _token.ibet_wst_name is not None
                _ibet_wst_tx.tx_params = IbetWSTTxParamsDeploy(
                    name=_token.ibet_wst_name, initial_owner=issuer_address
                )
                assert ETH_MASTER_ACCOUNT_ADDRESS is not None
                _ibet_wst_tx.tx_sender = ETH_MASTER_ACCOUNT_ADDRESS
                db.add(_ibet_wst_tx)

            # Register Avalanche IbetWST deployment transaction if avalanche is selected.
            if IbetWSTBlockchain.AVALANCHE in activate_blockchains:
                _ibet_wst_tx = AvaIbetWSTTx()
                _ibet_wst_tx.tx_id = tx_id
                _ibet_wst_tx.tx_type = IbetWSTTxType.DEPLOY
                _ibet_wst_tx.version = IbetWSTVersion.V_1
                _ibet_wst_tx.status = IbetWSTTxStatus.PENDING
                assert _token.ibet_wst_name is not None
                _ibet_wst_tx.tx_params = IbetWSTTxParamsDeploy(
                    name=_token.ibet_wst_name, initial_owner=issuer_address
                )
                assert AVA_MASTER_ACCOUNT_ADDRESS is not None
                _ibet_wst_tx.tx_sender = AVA_MASTER_ACCOUNT_ADDRESS
                db.add(_ibet_wst_tx)

    # Register operation log
    operation_log = TokenUpdateOperationLog()
    operation_log.token_address = token_address
    operation_log.issuer_address = issuer_address
    operation_log.type = TokenType.IBET_STRAIGHT_BOND
    operation_log.arguments = tx_params.model_dump(exclude_none=True)
    operation_log.original_contents = original_contents
    operation_log.operation_category = TokenUpdateOperationCategory.UPDATE
    db.add(operation_log)

    await db.commit()
    return


# GET: /bond/tokens/{token_address}/history
@router.get(
    "/tokens/{token_address}/history",
    operation_id="ListBondOperationLogHistory",
    response_model=ListTokenOperationLogHistoryResponse,
    responses=get_routers_responses(422),
)
async def list_bond_operation_log_history(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    request_query: Annotated[ListTokenOperationLogHistoryQuery, Query()],
):
    """List a bond token's operation-log history.

    Results can be filtered by operation category, modified-content text, and creation dates.
    The endpoint supports deterministic sorting and pagination and returns counts both before and after filtering.

    Errors:
    - 422: a query parameter is invalid.
    """
    stmt = select(TokenUpdateOperationLog).where(
        and_(
            TokenUpdateOperationLog.type == TokenType.IBET_STRAIGHT_BOND,
            TokenUpdateOperationLog.token_address == token_address,
        )
    )
    total = await db.scalar(
        stmt.with_only_columns(func.count())
        .select_from(TokenUpdateOperationLog)
        .order_by(None)
    )

    if request_query.operation_category:
        stmt = stmt.where(
            TokenUpdateOperationLog.operation_category
            == request_query.operation_category
        )
    if request_query.modified_contents:
        stmt = stmt.where(
            cast(TokenUpdateOperationLog.arguments, String).like(
                "%" + request_query.modified_contents + "%"
            )
        )
    if request_query.created_from:
        _created_from = datetime.strptime(
            request_query.created_from + ".000000", "%Y-%m-%d %H:%M:%S.%f"
        )
        stmt = stmt.where(
            TokenUpdateOperationLog.created
            >= local_tz.localize(_created_from).astimezone(utc_tz).replace(tzinfo=None)
        )
    if request_query.created_to:
        _created_to = datetime.strptime(
            request_query.created_to + ".999999", "%Y-%m-%d %H:%M:%S.%f"
        )
        stmt = stmt.where(
            TokenUpdateOperationLog.created
            <= local_tz.localize(_created_to).astimezone(utc_tz).replace(tzinfo=None)
        )

    count = await db.scalar(
        stmt.with_only_columns(func.count())
        .select_from(TokenUpdateOperationLog)
        .order_by(None)
    )

    # Sort
    match request_query.sort_item:
        case ListTokenHistorySortItem.operation_category:
            sort_attr = TokenUpdateOperationLog.operation_category
        case _:
            sort_attr = TokenUpdateOperationLog.created

    if request_query.sort_order == 0:  # ASC
        stmt = stmt.order_by(sort_attr)
    else:  # DESC
        stmt = stmt.order_by(desc(sort_attr))
    if request_query.sort_item != ListTokenHistorySortItem.created:
        # NOTE: Set secondary sort for consistent results
        stmt = stmt.order_by(desc(TokenUpdateOperationLog.created))

    # Pagination
    if request_query.limit is not None:
        stmt = stmt.limit(request_query.limit)
    if request_query.offset is not None:
        stmt = stmt.offset(request_query.offset)

    history: Sequence[TokenUpdateOperationLog] = (await db.scalars(stmt)).all()

    return json_response(
        {
            "result_set": {
                "count": count,
                "offset": request_query.offset,
                "limit": request_query.limit,
                "total": total,
            },
            "history": [
                {
                    "original_contents": h.original_contents,
                    "modified_contents": h.arguments,
                    "operation_category": h.operation_category,
                    "created": utc_tz.localize(h.created).astimezone(local_tz)
                    if h.created
                    else None,
                }
                for h in history
            ],
        }
    )


# GET: /bond/tokens/{token_address}/additional_issue
@router.get(
    "/tokens/{token_address}/additional_issue",
    operation_id="ListBondAdditionalIssuanceHistory",
    response_model=IssueRedeemHistoryResponse,
    responses=get_routers_responses(InvalidParameterError, 404, 422),
)
async def list_bond_additional_issuance_history(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    request_query: Annotated[ListAdditionalIssuanceHistoryQuery, Query()],
):
    """List a bond token's additional-issuance history.

    Results support sorting and pagination and may not include a just-completed issuance until it is available.
    Failed and pending tokens are not available for this request.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is pending.
    - 404: the token is not present or failed.
    - 422: a query parameter is invalid.
    """
    # Get token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Get history record
    stmt = select(IDXIssueRedeem).where(
        and_(
            IDXIssueRedeem.event_type == IDXIssueRedeemEventType.ISSUE,
            IDXIssueRedeem.token_address == token_address,
        )
    )
    total = await db.scalar(
        stmt.with_only_columns(func.count()).select_from(IDXIssueRedeem).order_by(None)
    )
    count = total

    # Sort
    match request_query.sort_item:
        case IssueRedeemSortItem.LOCKED_ADDRESS:
            sort_attr = IDXIssueRedeem.locked_address
        case IssueRedeemSortItem.TARGET_ADDRESS:
            sort_attr = IDXIssueRedeem.target_address
        case IssueRedeemSortItem.AMOUNT:
            sort_attr = IDXIssueRedeem.amount
        case _:
            sort_attr = IDXIssueRedeem.block_timestamp

    if request_query.sort_order == 0:  # ASC
        stmt = stmt.order_by(sort_attr)
        if request_query.sort_item == IssueRedeemSortItem.BLOCK_TIMESTAMP:
            stmt = stmt.order_by(IDXIssueRedeem.id)
    else:  # DESC
        stmt = stmt.order_by(desc(sort_attr))
        if request_query.sort_item == IssueRedeemSortItem.BLOCK_TIMESTAMP:
            stmt = stmt.order_by(desc(IDXIssueRedeem.id))
    if request_query.sort_item != IssueRedeemSortItem.BLOCK_TIMESTAMP:
        # NOTE: Set secondary sort for consistent results
        stmt = stmt.order_by(desc(IDXIssueRedeem.block_timestamp))

    # Pagination
    if request_query.limit is not None:
        stmt = stmt.limit(request_query.limit)
    if request_query.offset is not None:
        stmt = stmt.offset(request_query.offset)

    _events: Sequence[IDXIssueRedeem] = (await db.scalars(stmt)).all()

    history: list[dict[str, Any]] = []
    for _event in _events:
        if _event.block_timestamp is None:
            continue
        block_timestamp_utc = pytz.timezone("UTC").localize(_event.block_timestamp)
        history.append(
            {
                "transaction_hash": _event.transaction_hash,
                "token_address": token_address,
                "locked_address": _event.locked_address,
                "target_address": _event.target_address,
                "amount": _event.amount,
                "block_timestamp": block_timestamp_utc.astimezone(local_tz).isoformat(),
            }
        )

    return json_response(
        {
            "result_set": {
                "count": count,
                "offset": request_query.offset,
                "limit": request_query.limit,
                "total": total,
            },
            "history": history,
        }
    )


# POST: /bond/tokens/{token_address}/additional_issue
@router.post(
    "/tokens/{token_address}/additional_issue",
    operation_id="IssueAdditionalBond",
    response_model=None,
    responses=get_routers_responses(
        InvalidParameterError,
        AuthorizationError,
        404,
        422,
        SendTransactionError,
    ),
)
async def issue_additional_bond(
    db: DBAsyncSession,
    request: Request,
    data: IbetStraightBondAdditionalIssue,
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Issue an additional amount of an ibetStraightBond.

    The request completes after the additional issuance succeeds.
    The result may not appear in the issuance-history endpoint immediately.
    Only an issuer-owned, non-pending token can be used.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is pending.
    - 401 `AuthorizationError` (code 1): authentication fails.
    - 404: the token is not present, failed, or not owned by the issuer.
    - 422: the request or a header is invalid.
    - 503 `SendTransactionError` (code 2): the transaction cannot be sent.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    _account, decrypt_password = await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Get private key
    keyfile_json = _account.keyfile
    private_key = _decode_private_key(keyfile_json, decrypt_password)

    # Get Token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Send transaction
    try:
        await IbetStraightBondContract(token_address).additional_issue(
            tx_params=AdditionalIssueParams(**data.model_dump()),
            tx_sender=issuer_address,
            tx_sender_key=private_key,
        )
    except SendTransactionError, ContractRevertError:
        raise SendTransactionError("failed to send transaction")

    return


# GET: /bond/tokens/{token_address}/additional_issue/batch
@router.get(
    "/tokens/{token_address}/additional_issue/batch",
    operation_id="ListAllBatchAdditionalBondIssue",
    response_model=ListBatchIssueRedeemUploadResponse,
    responses=get_routers_responses(422),
)
async def list_all_batch_additional_bond_issue(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    get_query: Annotated[ListAllAdditionalIssueUploadQuery, Query()],
    issuer_address: Annotated[Optional[str], Header()] = None,
):
    """List additional-issuance batch uploads for a bond token.

    Results can be filtered by issuer and processing state.
    Results are ordered by upload creation time and paginated.

    Errors:
    - 422: a query parameter is invalid.
    """
    # Get a list of uploads
    stmt = select(BatchIssueRedeemUpload).where(
        and_(
            BatchIssueRedeemUpload.token_address == token_address,
            BatchIssueRedeemUpload.token_type == TokenType.IBET_STRAIGHT_BOND,
            BatchIssueRedeemUpload.category == BatchIssueRedeemProcessingCategory.ISSUE,
        )
    )

    if issuer_address is not None:
        stmt = stmt.where(BatchIssueRedeemUpload.issuer_address == issuer_address)

    total = await db.scalar(
        stmt.with_only_columns(func.count())
        .select_from(BatchIssueRedeemUpload)
        .order_by(None)
    )

    if get_query.processed is not None:
        stmt = stmt.where(BatchIssueRedeemUpload.processed == get_query.processed)

    count = await db.scalar(
        stmt.with_only_columns(func.count())
        .select_from(BatchIssueRedeemUpload)
        .order_by(None)
    )

    # Sort
    if get_query.sort_order == 0:  # ASC
        stmt = stmt.order_by(BatchIssueRedeemUpload.created)
    else:  # DESC
        stmt = stmt.order_by(desc(BatchIssueRedeemUpload.created))

    # Pagination
    if get_query.limit is not None:
        stmt = stmt.limit(get_query.limit)
    if get_query.offset is not None:
        stmt = stmt.offset(get_query.offset)

    _upload_list: Sequence[BatchIssueRedeemUpload] = (await db.scalars(stmt)).all()

    uploads: list[dict[str, Any]] = []
    for _upload in _upload_list:
        if _upload.created is None:
            continue
        created_utc = pytz.timezone("UTC").localize(_upload.created)
        uploads.append(
            {
                "batch_id": _upload.upload_id,
                "issuer_address": _upload.issuer_address,
                "token_type": _upload.token_type,
                "token_address": _upload.token_address,
                "processed": _upload.processed,
                "created": created_utc.astimezone(local_tz).isoformat(),
            }
        )

    resp: dict[str, Any] = {
        "result_set": {
            "count": count,
            "offset": get_query.offset,
            "limit": get_query.limit,
            "total": total,
        },
        "uploads": uploads,
    }
    return json_response(resp)


# POST: /bond/tokens/{token_address}/additional_issue/batch
@router.post(
    "/tokens/{token_address}/additional_issue/batch",
    operation_id="IssueAdditionalBondsInBatch",
    response_model=BatchIssueRedeemUploadIdResponse,
    responses=get_routers_responses(
        InvalidParameterError, AuthorizationError, 404, 422
    ),
)
async def issue_additional_bonds_in_batch(
    db: DBAsyncSession,
    request: Request,
    data: List[IbetStraightBondAdditionalIssue],
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Queue additional bond issuances for asynchronous batch processing.

    The request accepts the batch and returns its batch identifier without waiting for the issuances to finish.
    Poll the batch-status endpoint with the returned identifier to monitor progress and item results.
    Only an authenticated issuer-owned, non-pending token can be queued.

    The request list must contain at least one item.

    Errors:
    - 400 `InvalidParameterError` (code 1): the list is empty or the token is pending.
    - 401 `AuthorizationError` (code 1): authentication fails.
    - 404: the token is not present, failed, or not owned by the issuer.
    - 422: the request or a header is invalid.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Validate params
    if len(data) < 1:
        raise InvalidParameterError("list length must be at least one")

    # Authentication
    await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Check token status
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Generate upload_id
    upload_id = str(uuid.uuid4())

    # Add batch data
    _batch_upload = BatchIssueRedeemUpload()
    _batch_upload.upload_id = upload_id
    _batch_upload.issuer_address = issuer_address
    _batch_upload.token_type = TokenType.IBET_STRAIGHT_BOND
    _batch_upload.token_address = token_address
    _batch_upload.category = BatchIssueRedeemProcessingCategory.ISSUE
    _batch_upload.processed = False
    db.add(_batch_upload)

    for _item in data:
        _batch_issue = BatchIssueRedeem()
        _batch_issue.upload_id = upload_id
        _batch_issue.account_address = _item.account_address
        _batch_issue.amount = _item.amount
        _batch_issue.status = 0
        db.add(_batch_issue)

    await db.commit()

    return json_response({"batch_id": upload_id})


# GET: /bond/tokens/{token_address}/additional_issue/batch/{batch_id}
@router.get(
    "/tokens/{token_address}/additional_issue/batch/{batch_id}",
    operation_id="RetrieveBatchAdditionalBondIssueStatus",
    response_model=GetBatchIssueRedeemResponse,
    responses=get_routers_responses(404, 422),
)
async def retrieve_batch_additional_bond_issue_status(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    batch_id: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
):
    """Retrieve the status and item results of an additional-issuance batch.

    The response reports the batch creation time, aggregate processing state, and current item results, including personal information when available.
    Poll this endpoint until the batch is marked as processed.

    The token, batch identifier, issuer, and issuance category must match.

    Errors:
    - 404: no matching batch exists for the supplied token and issuer.
    - 422: a header is invalid.
    """

    # Validate Headers
    validate_headers(issuer_address=(issuer_address, address_is_valid_address))

    # Upload Existence Check
    batch: Optional[BatchIssueRedeemUpload] = (
        await db.scalars(
            select(BatchIssueRedeemUpload)
            .where(
                and_(
                    BatchIssueRedeemUpload.upload_id == batch_id,
                    BatchIssueRedeemUpload.issuer_address == issuer_address,
                    BatchIssueRedeemUpload.token_type == TokenType.IBET_STRAIGHT_BOND,
                    BatchIssueRedeemUpload.token_address == token_address,
                    BatchIssueRedeemUpload.category
                    == BatchIssueRedeemProcessingCategory.ISSUE,
                )
            )
            .limit(1)
        )
    ).first()
    if batch is None:
        raise HTTPException(status_code=404, detail="batch not found")

    # Get Batch Records
    record_list: Sequence[tuple[BatchIssueRedeem, IDXPersonalInfo | None]] = (
        (
            await db.execute(
                select(BatchIssueRedeem, IDXPersonalInfo)
                .outerjoin(
                    IDXPersonalInfo,
                    and_(
                        BatchIssueRedeem.account_address
                        == IDXPersonalInfo.account_address,
                        IDXPersonalInfo.issuer_address == issuer_address,
                    ),
                )
                .where(BatchIssueRedeem.upload_id == batch_id)
            )
        )
        .tuples()
        .all()
    )

    personal_info_default: dict[str, None] = {
        "key_manager": None,
        "name": None,
        "postal_code": None,
        "address": None,
        "email": None,
        "birth": None,
        "is_corporate": None,
        "tax_category": None,
    }

    return json_response(
        {
            "processed": batch.processed,
            "created": (
                batch.created.replace(tzinfo=UTC).astimezone(local_tz).isoformat()
                if batch.created is not None
                else None
            ),
            "results": [
                {
                    "account_address": record[0].account_address,
                    "amount": record[0].amount,
                    "status": record[0].status,
                    "personal_information": (
                        record[1].personal_info if record[1] else personal_info_default
                    ),
                }
                for record in record_list
            ],
        }
    )


# GET: /bond/tokens/{token_address}/redeem
@router.get(
    "/tokens/{token_address}/redeem",
    operation_id="ListBondRedemptionHistory",
    response_model=IssueRedeemHistoryResponse,
    responses=get_routers_responses(InvalidParameterError, 404, 422),
)
async def list_bond_redemption_history(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    get_query: Annotated[ListRedeemHistoryQuery, Query()],
):
    """List a bond token's redemption history.

    Results support deterministic sorting and pagination and may not include a just-completed redemption until it is available.
    Failed and pending tokens are not available for this request.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is pending.
    - 404: the token is not present or failed.
    - 422: a query parameter is invalid.
    """
    # Get token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Get history record
    stmt = select(IDXIssueRedeem).where(
        and_(
            IDXIssueRedeem.event_type == IDXIssueRedeemEventType.REDEEM,
            IDXIssueRedeem.token_address == token_address,
        )
    )
    total = await db.scalar(
        stmt.with_only_columns(func.count()).select_from(IDXIssueRedeem).order_by(None)
    )
    count = total

    # Sort
    match get_query.sort_item:
        case IssueRedeemSortItem.LOCKED_ADDRESS:
            sort_attr = IDXIssueRedeem.locked_address
        case IssueRedeemSortItem.TARGET_ADDRESS:
            sort_attr = IDXIssueRedeem.target_address
        case IssueRedeemSortItem.AMOUNT:
            sort_attr = IDXIssueRedeem.amount
        case _:
            sort_attr = IDXIssueRedeem.block_timestamp

    if get_query.sort_order == 0:  # ASC
        stmt = stmt.order_by(sort_attr)
        if get_query.sort_item == IssueRedeemSortItem.BLOCK_TIMESTAMP:
            stmt = stmt.order_by(IDXIssueRedeem.id)
    else:  # DESC
        stmt = stmt.order_by(desc(sort_attr))
        if get_query.sort_item == IssueRedeemSortItem.BLOCK_TIMESTAMP:
            stmt = stmt.order_by(desc(IDXIssueRedeem.id))
    if get_query.sort_item != IssueRedeemSortItem.BLOCK_TIMESTAMP:
        # NOTE: Set secondary sort for consistent results
        stmt = stmt.order_by(desc(IDXIssueRedeem.block_timestamp))

    # Pagination
    if get_query.limit is not None:
        stmt = stmt.limit(get_query.limit)
    if get_query.offset is not None:
        stmt = stmt.offset(get_query.offset)

    _events: Sequence[IDXIssueRedeem] = (await db.scalars(stmt)).all()

    history: list[dict[str, Any]] = []
    for _event in _events:
        if _event.block_timestamp is None:
            continue
        block_timestamp_utc = pytz.timezone("UTC").localize(_event.block_timestamp)
        history.append(
            {
                "transaction_hash": _event.transaction_hash,
                "token_address": token_address,
                "locked_address": _event.locked_address,
                "target_address": _event.target_address,
                "amount": _event.amount,
                "block_timestamp": block_timestamp_utc.astimezone(local_tz).isoformat(),
            }
        )

    return json_response(
        {
            "result_set": {
                "count": count,
                "offset": get_query.offset,
                "limit": get_query.limit,
                "total": total,
            },
            "history": history,
        }
    )


# POST: /bond/tokens/{token_address}/redeem
@router.post(
    "/tokens/{token_address}/redeem",
    operation_id="RedeemBond",
    response_model=None,
    responses=get_routers_responses(
        InvalidParameterError,
        AuthorizationError,
        404,
        422,
        SendTransactionError,
    ),
)
async def redeem_bond(
    db: DBAsyncSession,
    request: Request,
    data: IbetStraightBondRedeem,
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Redeem an amount of an ibetStraightBond.

    The request completes after the redemption succeeds.
    The result may not appear in the redemption-history endpoint immediately.
    Only an issuer-owned, non-pending token can be redeemed.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is pending.
    - 401 `AuthorizationError` (code 1): authentication fails.
    - 404: the token is not present, failed, or not owned by the issuer.
    - 422: the request or a header is invalid.
    - 503 `SendTransactionError` (code 2): the transaction cannot be sent.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    _account, decrypt_password = await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Get private key
    keyfile_json = _account.keyfile
    private_key = _decode_private_key(keyfile_json, decrypt_password)

    # Get Token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Send transaction
    try:
        await IbetStraightBondContract(token_address).redeem(
            tx_params=RedeemParams(**data.model_dump()),
            tx_sender=issuer_address,
            tx_sender_key=private_key,
        )
    except SendTransactionError, ContractRevertError:
        raise SendTransactionError("failed to send transaction")

    return


# GET: /bond/tokens/{token_address}/redeem/batch
@router.get(
    "/tokens/{token_address}/redeem/batch",
    operation_id="ListAllBatchBondRedemption",
    response_model=ListBatchIssueRedeemUploadResponseWithResult,
    responses=get_routers_responses(422),
)
async def list_all_batch_bond_redemption(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    get_query: Annotated[ListAllRedeemUploadQuery, Query()],
    issuer_address: Annotated[Optional[str], Header()] = None,
):
    """List redemption batch uploads and their item results.

    Results include current item states and can be filtered by issuer and processing state.
    Results are ordered by upload creation time and paginated.

    Errors:
    - 422: a query parameter is invalid.
    """
    # Get a list of uploads
    stmt = select(BatchIssueRedeemUpload).where(
        and_(
            BatchIssueRedeemUpload.token_address == token_address,
            BatchIssueRedeemUpload.token_type == TokenType.IBET_STRAIGHT_BOND,
            BatchIssueRedeemUpload.category
            == BatchIssueRedeemProcessingCategory.REDEEM,
        )
    )

    if issuer_address is not None:
        stmt = stmt.where(BatchIssueRedeemUpload.issuer_address == issuer_address)

    total = await db.scalar(
        stmt.with_only_columns(func.count())
        .select_from(BatchIssueRedeemUpload)
        .order_by(None)
    )

    if get_query.processed is not None:
        stmt = stmt.where(BatchIssueRedeemUpload.processed == get_query.processed)

    count = await db.scalar(
        stmt.with_only_columns(func.count())
        .select_from(BatchIssueRedeemUpload)
        .order_by(None)
    )

    # Sort
    if get_query.sort_order == 0:  # ASC
        stmt = stmt.order_by(BatchIssueRedeemUpload.created)
    else:  # DESC
        stmt = stmt.order_by(desc(BatchIssueRedeemUpload.created))

    # Pagination
    if get_query.limit is not None:
        stmt = stmt.limit(get_query.limit)
    if get_query.offset is not None:
        stmt = stmt.offset(get_query.offset)

    _upload_list: Sequence[BatchIssueRedeemUpload] = (await db.scalars(stmt)).all()
    upload_ids = [_upload.upload_id for _upload in _upload_list]

    # Get issuer_address from token_address
    if issuer_address is None:
        _token: Token | None = (
            await db.scalars(
                select(Token)
                .options(defer(Token.abi))
                .where(Token.token_address == token_address)
                .limit(1)
            )
        ).first()
        if _token is not None:
            issuer_address = _token.issuer_address

    # Get Batch Records
    record_list: Sequence[tuple[BatchIssueRedeem, IDXPersonalInfo | None]] = []
    if upload_ids:
        record_list = (
            (
                await db.execute(
                    select(BatchIssueRedeem, IDXPersonalInfo)
                    .outerjoin(
                        IDXPersonalInfo,
                        and_(
                            BatchIssueRedeem.account_address
                            == IDXPersonalInfo.account_address,
                            IDXPersonalInfo.issuer_address == issuer_address,
                        ),
                    )
                    .where(BatchIssueRedeem.upload_id.in_(upload_ids))
                )
            )
            .tuples()
            .all()
        )

    # Group records by upload_id
    record_list_by_upload_id: defaultdict[
        str, list[tuple[BatchIssueRedeem, IDXPersonalInfo | None]]
    ] = defaultdict(list)
    for record in record_list:
        record_list_by_upload_id[record[0].upload_id].append(record)

    personal_info_default: dict[str, None] = {
        "key_manager": None,
        "name": None,
        "postal_code": None,
        "address": None,
        "email": None,
        "birth": None,
        "is_corporate": None,
        "tax_category": None,
    }
    uploads: list[dict[str, Any]] = []
    for _upload in _upload_list:
        if _upload.created is None:
            continue
        created_utc = pytz.timezone("UTC").localize(_upload.created)
        results = [
            {
                "account_address": record[0].account_address,
                "amount": record[0].amount,
                "status": record[0].status,
                "personal_information": (
                    record[1].personal_info if record[1] else personal_info_default
                ),
            }
            for record in record_list_by_upload_id[_upload.upload_id]
        ]
        uploads.append(
            {
                "batch_id": _upload.upload_id,
                "issuer_address": _upload.issuer_address,
                "token_type": _upload.token_type,
                "token_address": _upload.token_address,
                "processed": _upload.processed,
                "created": created_utc.astimezone(local_tz).isoformat(),
                "results": results,
            }
        )

    resp: dict[str, Any] = {
        "result_set": {
            "count": count,
            "offset": get_query.offset,
            "limit": get_query.limit,
            "total": total,
        },
        "uploads": uploads,
    }
    return json_response(resp)


# POST: /bond/tokens/{token_address}/redeem/batch
@router.post(
    "/tokens/{token_address}/redeem/batch",
    operation_id="RedeemBondsInBatch",
    response_model=BatchIssueRedeemUploadIdResponse,
    responses=get_routers_responses(
        InvalidParameterError, AuthorizationError, 404, 422
    ),
)
async def redeem_bonds_in_batch(
    db: DBAsyncSession,
    request: Request,
    data: List[IbetStraightBondRedeem],
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Queue bond redemptions for asynchronous batch processing.

    The request accepts the batch and returns its batch identifier without waiting for the redemptions to finish.
    Poll the batch-status endpoint with the returned identifier to monitor progress and item results.
    Only an authenticated issuer-owned, non-pending token can be queued.

    The request list must contain at least one item.

    Errors:
    - 400 `InvalidParameterError` (code 1): the list is empty or the token is pending.
    - 401 `AuthorizationError` (code 1): authentication fails.
    - 404: the token is not present, failed, or not owned by the issuer.
    - 422: the request or a header is invalid.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Validate params
    if len(data) < 1:
        raise InvalidParameterError("list length must be at least one")

    # Authentication
    await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Check token status
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Generate upload_id
    upload_id = str(uuid.uuid4())

    # Add batch data
    _batch_upload = BatchIssueRedeemUpload()
    _batch_upload.upload_id = upload_id
    _batch_upload.issuer_address = issuer_address
    _batch_upload.token_type = TokenType.IBET_STRAIGHT_BOND
    _batch_upload.token_address = token_address
    _batch_upload.category = BatchIssueRedeemProcessingCategory.REDEEM
    _batch_upload.processed = False
    db.add(_batch_upload)

    for _item in data:
        _batch_issue = BatchIssueRedeem()
        _batch_issue.upload_id = upload_id
        _batch_issue.account_address = _item.account_address
        _batch_issue.amount = _item.amount
        _batch_issue.status = 0
        db.add(_batch_issue)

    await db.commit()

    return json_response({"batch_id": upload_id})


# GET: /bond/tokens/{token_address}/redeem/batch/{batch_id}
@router.get(
    "/tokens/{token_address}/redeem/batch/{batch_id}",
    operation_id="RetrieveBatchBondRedemptionStatus",
    response_model=GetBatchIssueRedeemResponse,
    responses=get_routers_responses(404, 422),
)
async def retrieve_batch_bond_redemption_status(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    batch_id: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
):
    """Retrieve the status and item results of a bond-redemption batch.

    The response reports the batch creation time, aggregate processing state, and current item results, including personal information when available.
    Poll this endpoint until the batch is marked as processed.

    The token, batch identifier, issuer, and redemption category must match.

    Errors:
    - 404: no matching batch exists for the supplied token and issuer.
    - 422: a header is invalid.
    """

    # Validate Headers
    validate_headers(issuer_address=(issuer_address, address_is_valid_address))

    # Upload Existence Check
    batch: Optional[BatchIssueRedeemUpload] = (
        await db.scalars(
            select(BatchIssueRedeemUpload)
            .where(
                and_(
                    BatchIssueRedeemUpload.upload_id == batch_id,
                    BatchIssueRedeemUpload.issuer_address == issuer_address,
                    BatchIssueRedeemUpload.token_type == TokenType.IBET_STRAIGHT_BOND,
                    BatchIssueRedeemUpload.token_address == token_address,
                    BatchIssueRedeemUpload.category
                    == BatchIssueRedeemProcessingCategory.REDEEM,
                )
            )
            .limit(1)
        )
    ).first()
    if batch is None:
        raise HTTPException(status_code=404, detail="batch not found")

    # Get Batch Records
    record_list: Sequence[tuple[BatchIssueRedeem, IDXPersonalInfo | None]] = (
        (
            await db.execute(
                select(BatchIssueRedeem, IDXPersonalInfo)
                .outerjoin(
                    IDXPersonalInfo,
                    and_(
                        BatchIssueRedeem.account_address
                        == IDXPersonalInfo.account_address,
                        IDXPersonalInfo.issuer_address == issuer_address,
                    ),
                )
                .where(BatchIssueRedeem.upload_id == batch_id)
            )
        )
        .tuples()
        .all()
    )

    personal_info_default: dict[str, None] = {
        "key_manager": None,
        "name": None,
        "postal_code": None,
        "address": None,
        "email": None,
        "birth": None,
        "is_corporate": None,
        "tax_category": None,
    }

    return json_response(
        {
            "processed": batch.processed,
            "created": (
                batch.created.replace(tzinfo=UTC).astimezone(local_tz).isoformat()
                if batch.created is not None
                else None
            ),
            "results": [
                {
                    "account_address": record[0].account_address,
                    "amount": record[0].amount,
                    "status": record[0].status,
                    "personal_information": (
                        record[1].personal_info if record[1] else personal_info_default
                    ),
                }
                for record in record_list
            ],
        }
    )


# GET: /bond/tokens/{token_address}/scheduled_events
@router.get(
    "/tokens/{token_address}/scheduled_events",
    operation_id="ListAllScheduledBondTokenUpdateEvents",
    response_model=List[ScheduledEventResponse],
)
async def list_all_scheduled_bond_token_update_events(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[Optional[str], Header()] = None,
):
    """List scheduled update events for a bond token.

    Events can be filtered by issuer.
    Soft-deleted events are included and identified in the response.

    Errors:
    - No endpoint-specific 4xx or 5xx errors are raised.
    """

    if issuer_address is None:
        _token_events: Sequence[ScheduledEvents] = (
            await db.scalars(
                select(ScheduledEvents)
                .where(
                    and_(
                        ScheduledEvents.token_type == TokenType.IBET_STRAIGHT_BOND,
                        ScheduledEvents.token_address == token_address,
                    )
                )
                .order_by(ScheduledEvents.id)
            )
        ).all()
    else:
        _token_events: Sequence[ScheduledEvents] = (
            await db.scalars(
                select(ScheduledEvents)
                .where(
                    and_(
                        ScheduledEvents.token_type == TokenType.IBET_STRAIGHT_BOND,
                        ScheduledEvents.issuer_address == issuer_address,
                        ScheduledEvents.token_address == token_address,
                    )
                )
                .order_by(ScheduledEvents.id)
            )
        ).all()

    token_events: list[dict[str, Any]] = []
    for _token_event in _token_events:
        if _token_event.created is None:
            continue
        created_utc = pytz.timezone("UTC").localize(_token_event.created)
        scheduled_datetime_utc = pytz.timezone("UTC").localize(
            _token_event.scheduled_datetime
        )
        token_events.append(
            {
                "scheduled_event_id": _token_event.event_id,
                "token_address": token_address,
                "token_type": TokenType.IBET_STRAIGHT_BOND,
                "scheduled_datetime": scheduled_datetime_utc.astimezone(
                    local_tz
                ).isoformat(),
                "event_type": _token_event.event_type,
                "status": _token_event.status,
                "data": _token_event.data,
                "created": created_utc.astimezone(local_tz).isoformat(),
                "is_soft_deleted": _token_event.is_soft_deleted,
            }
        )
    return json_response(token_events)


# POST: /bond/tokens/{token_address}/scheduled_events
@router.post(
    "/tokens/{token_address}/scheduled_events",
    operation_id="ScheduleBondTokenUpdateEvent",
    response_model=ScheduledEventIdResponse,
    responses=get_routers_responses(
        InvalidParameterError,
        OperationNotSupportedVersionError,
        AuthorizationError,
        404,
        422,
    ),
)
async def schedule_bond_token_update_event(
    db: DBAsyncSession,
    request: Request,
    event_data: IbetStraightBondScheduledUpdate,
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Schedule one bond-token update event for asynchronous execution.

    The request accepts the event with `PROCESSING` status and returns its identifier.
    Poll the scheduled-event retrieval endpoint to monitor its status.

    Only the authenticated issuer's non-pending token can be scheduled, and update attributes must be supported by its version.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is pending.
    - 400 `OperationNotSupportedVersionError` (code 6): an update attribute is unsupported by the token version.
    - 401 `AuthorizationError` (code 1): authentication fails.
    - 404: the token is not present, failed, or not owned by the issuer.
    - 422: the request or a header is invalid.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Verify that the token is issued by the issuer
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Verify that the token version supports the operation
    if _token.version < TokenVersion.V_23_12:
        if (
            event_data.data.face_value_currency is not None
            or event_data.data.interest_payment_currency is not None
            or event_data.data.redemption_value_currency is not None
            or event_data.data.base_fx_rate is not None
        ):
            raise OperationNotSupportedVersionError(
                f"the operation is not supported in {_token.version}"
            )

    if _token.version < TokenVersion.V_24_06:
        if event_data.data.require_personal_info_registered is not None:
            raise OperationNotSupportedVersionError(
                f"the operation is not supported in {_token.version}"
            )

    if _token.version < TokenVersion.V_24_09:
        if (
            event_data.data.redemption_date is not None
            or event_data.data.purpose is not None
        ):
            raise OperationNotSupportedVersionError(
                f"the operation is not supported in {_token.version}"
            )

    # Register an event
    _scheduled_event = ScheduledEvents()
    _scheduled_event.event_id = str(uuid.uuid4())
    _scheduled_event.issuer_address = issuer_address
    _scheduled_event.token_address = token_address
    _scheduled_event.token_type = TokenType.IBET_STRAIGHT_BOND
    _scheduled_event.scheduled_datetime = event_data.scheduled_datetime.astimezone(
        UTC
    ).replace(tzinfo=None)
    _scheduled_event.event_type = event_data.event_type
    _scheduled_event.data = event_data.data.model_dump()
    _scheduled_event.status = ScheduledEventStatus.PROCESSING
    db.add(_scheduled_event)
    await db.commit()

    return json_response({"scheduled_event_id": _scheduled_event.event_id})


# POST: /bond/tokens/{token_address}/scheduled_events/batch
@router.post(
    "/tokens/{token_address}/scheduled_events/batch",
    operation_id="ScheduleBondTokenUpdateEventsInBatch",
    response_model=ScheduledEventIdListResponse,
    responses=get_routers_responses(
        InvalidParameterError,
        OperationNotSupportedVersionError,
        AuthorizationError,
        404,
        422,
    ),
)
async def schedule_bond_token_update_events_in_batch(
    db: DBAsyncSession,
    request: Request,
    event_data_list: list[IbetStraightBondScheduledUpdate],
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Schedule multiple bond-token update events for asynchronous execution.

    The request accepts all events with `PROCESSING` status after their version checks succeed.
    The response returns the generated identifiers in request order.
    Poll the scheduled-event retrieval endpoint for each identifier to monitor progress.

    Only the authenticated issuer's non-pending token can be scheduled.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is pending.
    - 400 `OperationNotSupportedVersionError` (code 6): an update attribute is unsupported by the token version.
    - 401 `AuthorizationError` (code 1): authentication fails.
    - 404: the token is not present, failed, or not owned by the issuer.
    - 422: the request or a header is invalid.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Verify that the token is issued by the issuer
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    _event_id_list: list[str] = []
    for event_data in event_data_list:
        # Verify that the token version supports the operation
        if _token.version < TokenVersion.V_23_12:
            if (
                event_data.data.face_value_currency is not None
                or event_data.data.interest_payment_currency is not None
                or event_data.data.redemption_value_currency is not None
                or event_data.data.base_fx_rate is not None
            ):
                raise OperationNotSupportedVersionError(
                    f"the operation is not supported in {_token.version}"
                )

        if _token.version < TokenVersion.V_24_06:
            if event_data.data.require_personal_info_registered is not None:
                raise OperationNotSupportedVersionError(
                    f"the operation is not supported in {_token.version}"
                )

        if _token.version < TokenVersion.V_24_09:
            if (
                event_data.data.redemption_date is not None
                or event_data.data.purpose is not None
            ):
                raise OperationNotSupportedVersionError(
                    f"the operation is not supported in {_token.version}"
                )

        # Register an event
        _event_id = str(uuid.uuid4())
        _scheduled_event = ScheduledEvents()
        _scheduled_event.event_id = _event_id
        _scheduled_event.issuer_address = issuer_address
        _scheduled_event.token_address = token_address
        _scheduled_event.token_type = TokenType.IBET_STRAIGHT_BOND
        _scheduled_event.scheduled_datetime = event_data.scheduled_datetime.astimezone(
            UTC
        ).replace(tzinfo=None)
        _scheduled_event.event_type = event_data.event_type
        _scheduled_event.data = event_data.data.model_dump()
        _scheduled_event.status = ScheduledEventStatus.PROCESSING
        db.add(_scheduled_event)

        _event_id_list.append(_event_id)

    await db.commit()

    return json_response({"scheduled_event_id_list": _event_id_list})


# GET: /bond/tokens/{token_address}/scheduled_events/{scheduled_event_id}
@router.get(
    "/tokens/{token_address}/scheduled_events/{scheduled_event_id}",
    operation_id="RetrieveScheduledBondTokenUpdateEvent",
    response_model=ScheduledEventResponse,
    responses=get_routers_responses(404),
)
async def retrieve_scheduled_bond_token_update_event(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    scheduled_event_id: Annotated[str, Path()],
    issuer_address: Annotated[Optional[str], Header()] = None,
):
    """Retrieve one scheduled bond-token update event.

    The event can be scoped by the optional issuer header.

    Errors:
    - 404: no event matches the token, issuer, and event identifier.
    """

    if issuer_address is None:
        _token_event: ScheduledEvents | None = (
            await db.scalars(
                select(ScheduledEvents)
                .where(
                    and_(
                        ScheduledEvents.token_type == TokenType.IBET_STRAIGHT_BOND,
                        ScheduledEvents.event_id == scheduled_event_id,
                        ScheduledEvents.token_address == token_address,
                    )
                )
                .limit(1)
            )
        ).first()
    else:
        _token_event: ScheduledEvents | None = (
            await db.scalars(
                select(ScheduledEvents)
                .where(
                    and_(
                        ScheduledEvents.token_type == TokenType.IBET_STRAIGHT_BOND,
                        ScheduledEvents.event_id == scheduled_event_id,
                        ScheduledEvents.issuer_address == issuer_address,
                        ScheduledEvents.token_address == token_address,
                    )
                )
                .limit(1)
            )
        ).first()
    if _token_event is None:
        raise HTTPException(status_code=404, detail="event not found")

    scheduled_datetime_utc = pytz.timezone("UTC").localize(
        _token_event.scheduled_datetime
    )
    assert _token_event.created is not None
    created_utc = pytz.timezone("UTC").localize(_token_event.created)
    return json_response(
        {
            "scheduled_event_id": _token_event.event_id,
            "token_address": token_address,
            "token_type": TokenType.IBET_STRAIGHT_BOND,
            "scheduled_datetime": scheduled_datetime_utc.astimezone(
                local_tz
            ).isoformat(),
            "event_type": _token_event.event_type,
            "status": _token_event.status,
            "data": _token_event.data,
            "created": created_utc.astimezone(local_tz).isoformat(),
            "is_soft_deleted": _token_event.is_soft_deleted,
        }
    )


# DELETE: /bond/tokens/{token_address}/scheduled_events/{scheduled_event_id}
@router.delete(
    "/tokens/{token_address}/scheduled_events/{scheduled_event_id}",
    operation_id="DeleteScheduledBondTokenUpdateEvent",
    response_model=ScheduledEventResponse,
    responses=get_routers_responses(AuthorizationError, 404, 422),
)
async def delete_scheduled_bond_token_update_event(
    db: DBAsyncSession,
    request: Request,
    delete_param: Annotated[DeleteScheduledEventQuery, Query()],
    token_address: Annotated[str, Path()],
    scheduled_event_id: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Delete or soft-delete a scheduled bond-token update event.

    The authenticated issuer's matching event is deleted by default.
    When `soft_delete=true`, the event remains visible with `is_soft_deleted=true`.
    The response contains the event's state before deletion, with the requested deletion state reflected.

    Errors:
    - 401 `AuthorizationError` (code 1): authentication fails.
    - 404: no event matches the token, issuer, and event identifier.
    - 422: the query, request, or a header is invalid.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authorization
    await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Delete an event
    _token_event: ScheduledEvents | None = (
        await db.scalars(
            select(ScheduledEvents)
            .where(
                and_(
                    ScheduledEvents.token_type == TokenType.IBET_STRAIGHT_BOND,
                    ScheduledEvents.event_id == scheduled_event_id,
                    ScheduledEvents.issuer_address == issuer_address,
                    ScheduledEvents.token_address == token_address,
                )
            )
            .limit(1)
        )
    ).first()
    if _token_event is None:
        raise HTTPException(status_code=404, detail="event not found")

    scheduled_datetime_utc = pytz.timezone("UTC").localize(
        _token_event.scheduled_datetime
    )
    assert _token_event.created is not None
    created_utc = pytz.timezone("UTC").localize(_token_event.created)
    rtn = {
        "scheduled_event_id": _token_event.event_id,
        "token_address": token_address,
        "token_type": TokenType.IBET_STRAIGHT_BOND,
        "scheduled_datetime": scheduled_datetime_utc.astimezone(local_tz).isoformat(),
        "event_type": _token_event.event_type,
        "status": _token_event.status,
        "data": _token_event.data,
        "created": created_utc.astimezone(local_tz).isoformat(),
        "is_soft_deleted": delete_param.soft_delete,
    }

    if delete_param.soft_delete is True:
        _token_event.is_soft_deleted = True
        await db.merge(_token_event)
    else:
        await db.delete(_token_event)

    await db.commit()

    return json_response(rtn)


# GET: /bond/tokens/{token_address}/holders
@router.get(
    "/tokens/{token_address}/holders",
    operation_id="ListAllBondTokenHolders",
    response_model=HoldersResponse,
    responses=get_routers_responses(InvalidParameterError, 404, 422),
)
async def list_all_bond_token_holders(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    get_query: Annotated[ListAllHoldersQuery, Query()],
    issuer_address: Annotated[str, Header()],
):
    """List holder positions and information for a bond token.

    The endpoint combines balances, locked value, personal information, and holder-specific extra information.
    It supports filtering, deterministic sorting, and pagination over issuer-owned token holders.
    Former zero-balance holders are excluded unless explicitly requested.

    The issuer and token must exist, and the token must not be pending.

    Errors:
    - 400 `InvalidParameterError` (code 1): the issuer does not exist or the token is pending.
    - 404: the token is not present, failed, or not owned by the issuer.
    - 422: the query or `issuer-address` header is invalid.
    """
    # Validate Headers
    validate_headers(issuer_address=(issuer_address, address_is_valid_address))

    # Check issuer existence
    _account = (
        await db.scalars(
            select(Account).where(Account.issuer_address == issuer_address).limit(1)
        )
    ).first()
    if _account is None:
        raise InvalidParameterError("issuer does not exist")

    # Check token existence
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Base query
    locked_value = func.sum(IDXLockedPosition.value)
    total_balance = (
        coalesce(IDXPosition.balance, 0)
        + coalesce(IDXPosition.pending_transfer, 0)
        + coalesce(locked_value, 0)
        + coalesce(IDXPosition.exchange_balance, 0)
        + coalesce(IDXPosition.exchange_commitment, 0)
    )
    stmt = (
        select(
            IDXPosition,
            Nullable(locked_value),
            Nullable(IDXPersonalInfo),
            Nullable(TokenHolderExtraInfo),
            Nullable(func.max(IDXLockedPosition.modified)),
        )
        .outerjoin(
            IDXLockedPosition,
            and_(
                IDXLockedPosition.token_address == IDXPosition.token_address,
                IDXLockedPosition.account_address == IDXPosition.account_address,
            ),
        )
        .outerjoin(
            IDXPersonalInfo,
            and_(
                IDXPersonalInfo.issuer_address == issuer_address,
                IDXPersonalInfo.account_address == IDXPosition.account_address,
            ),
        )
        .outerjoin(
            TokenHolderExtraInfo,
            and_(
                TokenHolderExtraInfo.token_address == IDXPosition.token_address,
                TokenHolderExtraInfo.account_address == IDXPosition.account_address,
            ),
        )
        .where(IDXPosition.token_address == token_address)
        .group_by(
            IDXPosition.token_address,
            IDXPosition.account_address,
            IDXPersonalInfo.issuer_address,
            IDXPersonalInfo.account_address,
            TokenHolderExtraInfo.token_address,
            TokenHolderExtraInfo.account_address,
            IDXLockedPosition.token_address,
            IDXLockedPosition.account_address,
        )
    )
    match get_query.key_manager_type:
        case KeyManagerType.SELF:
            stmt = stmt.where(
                IDXPersonalInfo._personal_info["key_manager"].as_string() == "SELF"  # type: ignore
            )
        case KeyManagerType.OTHERS:
            stmt = stmt.where(
                IDXPersonalInfo._personal_info["key_manager"].as_string() != "SELF"  # type: ignore
            )
        case _:
            pass

    total = await db.scalar(
        select(func.count()).select_from(
            stmt.with_only_columns(1).order_by(None).subquery()
        )
    )

    # Apply filters
    if not get_query.include_former_holder:
        stmt = stmt.where(
            or_(
                IDXPosition.balance != 0,
                IDXPosition.exchange_balance != 0,
                IDXPosition.pending_transfer != 0,
                IDXPosition.exchange_commitment != 0,
                IDXLockedPosition.value != 0,
            )
        )

    if get_query.balance is not None and get_query.balance_operator is not None:
        match get_query.balance_operator:
            case ValueOperator.EQUAL:
                stmt = stmt.where(IDXPosition.balance == get_query.balance)
            case ValueOperator.GTE:
                stmt = stmt.where(IDXPosition.balance >= get_query.balance)
            case ValueOperator.LTE:
                stmt = stmt.where(IDXPosition.balance <= get_query.balance)

    if (
        get_query.pending_transfer is not None
        and get_query.pending_transfer_operator is not None
    ):
        match get_query.pending_transfer_operator:
            case ValueOperator.EQUAL:
                stmt = stmt.where(
                    IDXPosition.pending_transfer == get_query.pending_transfer
                )
            case ValueOperator.GTE:
                stmt = stmt.where(
                    IDXPosition.pending_transfer >= get_query.pending_transfer
                )
            case ValueOperator.LTE:
                stmt = stmt.where(
                    IDXPosition.pending_transfer <= get_query.pending_transfer
                )

    if get_query.locked is not None and get_query.locked_operator is not None:
        match get_query.locked_operator:
            case ValueOperator.EQUAL:
                stmt = stmt.having(coalesce(locked_value, 0) == get_query.locked)
            case ValueOperator.GTE:
                stmt = stmt.having(coalesce(locked_value, 0) >= get_query.locked)
            case ValueOperator.LTE:
                stmt = stmt.having(coalesce(locked_value, 0) <= get_query.locked)

    if (
        get_query.balance_and_pending_transfer is not None
        and get_query.balance_and_pending_transfer_operator is not None
    ):
        match get_query.balance_and_pending_transfer_operator:
            case ValueOperator.EQUAL:
                stmt = stmt.where(
                    IDXPosition.balance + IDXPosition.pending_transfer
                    == get_query.balance_and_pending_transfer
                )
            case ValueOperator.GTE:
                stmt = stmt.where(
                    IDXPosition.balance + IDXPosition.pending_transfer
                    >= get_query.balance_and_pending_transfer
                )
            case ValueOperator.LTE:
                stmt = stmt.where(
                    IDXPosition.balance + IDXPosition.pending_transfer
                    <= get_query.balance_and_pending_transfer
                )

    if (
        get_query.total_balance is not None
        and get_query.total_balance_operator is not None
    ):
        match get_query.total_balance_operator:
            case ValueOperator.EQUAL:
                stmt = stmt.having(total_balance == get_query.total_balance)
            case ValueOperator.GTE:
                stmt = stmt.having(total_balance >= get_query.total_balance)
            case ValueOperator.LTE:
                stmt = stmt.having(total_balance <= get_query.total_balance)

    if get_query.account_address is not None:
        stmt = stmt.where(
            IDXPosition.account_address.like("%" + get_query.account_address + "%")
        )

    if get_query.holder_name is not None:
        stmt = stmt.where(
            IDXPersonalInfo._personal_info["name"]  # type: ignore
            .as_string()
            .like("%" + get_query.holder_name + "%")
        )

    if get_query.key_manager is not None:
        stmt = stmt.where(
            IDXPersonalInfo._personal_info["key_manager"]  # type: ignore
            .as_string()
            .like("%" + get_query.key_manager + "%")
        )

    count = await db.scalar(
        select(func.count()).select_from(
            stmt.with_only_columns(1).order_by(None).subquery()
        )
    )

    # Sort
    if get_query.sort_item == ListAllHoldersSortItem.holder_name:
        sort_attr = IDXPersonalInfo._personal_info["name"].as_string()  # type: ignore
    elif get_query.sort_item == ListAllHoldersSortItem.key_manager:
        sort_attr = IDXPersonalInfo._personal_info["key_manager"].as_string()  # type: ignore
    elif get_query.sort_item == ListAllHoldersSortItem.total_balance:
        sort_attr = total_balance
    elif get_query.sort_item == ListAllHoldersSortItem.locked:
        sort_attr = locked_value
    elif get_query.sort_item == ListAllHoldersSortItem.balance_and_pending_transfer:
        sort_attr = IDXPosition.balance + IDXPosition.pending_transfer
    else:
        sort_attr = getattr(IDXPosition, get_query.sort_item)

    if get_query.sort_order == 0:  # ASC
        stmt = stmt.order_by(asc(sort_attr))
    else:  # DESC
        stmt = stmt.order_by(desc(sort_attr))
    if get_query.sort_item != ListAllHoldersSortItem.created:
        # NOTE: Set secondary sort for consistent results
        stmt = stmt.order_by(asc(IDXPosition.created))
    stmt = stmt.order_by(asc(IDXPosition.modified))

    # Pagination
    if get_query.limit is not None:
        stmt = stmt.limit(get_query.limit)
    if get_query.offset is not None:
        stmt = stmt.offset(get_query.offset)

    _holders: Sequence[
        tuple[
            IDXPosition,
            int | None,
            IDXPersonalInfo | None,
            TokenHolderExtraInfo | None,
            datetime | None,
        ]
    ] = (await db.execute(stmt)).tuples().all()

    personal_info_default: dict[str, None] = {
        "key_manager": None,
        "name": None,
        "postal_code": None,
        "address": None,
        "email": None,
        "birth": None,
        "is_corporate": None,
        "tax_category": None,
    }

    holders: list[dict[str, Any]] = []
    for (
        _position,
        _locked,
        _personal_info,
        _holder_extra_info,
        _lock_event_latest_created,
    ) in _holders:
        personal_info = (
            _personal_info.personal_info
            if _personal_info is not None
            else personal_info_default
        )
        if _position.modified is None and _lock_event_latest_created is not None:
            modified: datetime = _lock_event_latest_created
        elif _lock_event_latest_created is None and _position.modified is not None:
            modified: datetime = _position.modified
        else:
            assert _position.modified is not None
            assert _lock_event_latest_created is not None
            modified: datetime = (
                _position.modified
                if (_position.modified > _lock_event_latest_created)
                else _lock_event_latest_created
            )

        holders.append(
            {
                "account_address": _position.account_address,
                "personal_information": personal_info,
                "holder_extra_info": _holder_extra_info.extra_info()
                if _holder_extra_info is not None
                else TokenHolderExtraInfo.default_extra_info,
                "balance": _position.balance or 0,
                "exchange_balance": _position.exchange_balance or 0,
                "exchange_commitment": _position.exchange_commitment or 0,
                "pending_transfer": _position.pending_transfer or 0,
                "locked": _locked if _locked is not None else 0,
                "total_balance": (
                    (_position.balance or 0)
                    + (_position.pending_transfer or 0)
                    + (_locked if _locked is not None else 0)
                    + (_position.exchange_balance or 0)
                    + (_position.exchange_commitment or 0)
                ),
                "modified": modified,
            }
        )

    return json_response(
        {
            "result_set": {
                "count": count,
                "total": total,
                "limit": get_query.limit,
                "offset": get_query.offset,
            },
            "holders": holders,
        }
    )


# GET: /bond/tokens/{token_address}/holders/count
@router.get(
    "/tokens/{token_address}/holders/count",
    operation_id="CountBondTokenHolders",
    response_model=HolderCountResponse,
    responses=get_routers_responses(InvalidParameterError, 404, 422),
)
async def count_bond_token_holders(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
):
    """Count current nonzero holders of an issuer-owned bond token.

    The count includes accounts with balance, exchange balance or commitment, pending transfer, or locked value.
    The issuer and token must exist, and the token must not be pending.

    Errors:
    - 400 `InvalidParameterError` (code 1): the issuer does not exist or the token is pending.
    - 404: the token is not present, failed, or not owned by the issuer.
    - 422: the `issuer-address` header is invalid.
    """

    # Validate Headers
    validate_headers(issuer_address=(issuer_address, address_is_valid_address))

    # Get Account
    _account = (
        await db.scalars(
            select(Account).where(Account.issuer_address == issuer_address).limit(1)
        )
    ).first()
    if _account is None:
        raise InvalidParameterError("issuer does not exist")

    # Get Token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Get Holders
    stmt = (
        select(IDXPosition, func.sum(IDXLockedPosition.value))
        .outerjoin(
            IDXLockedPosition,
            and_(
                IDXLockedPosition.token_address == IDXPosition.token_address,
                IDXLockedPosition.account_address == IDXPosition.account_address,
            ),
        )
        .where(
            and_(
                IDXPosition.token_address == token_address,
                or_(
                    IDXPosition.balance != 0,
                    IDXPosition.exchange_balance != 0,
                    IDXPosition.pending_transfer != 0,
                    IDXPosition.exchange_commitment != 0,
                    IDXLockedPosition.value != 0,
                ),
            )
        )
        .group_by(
            IDXPosition.token_address,
            IDXPosition.account_address,
            IDXLockedPosition.token_address,
            IDXLockedPosition.account_address,
        )
    )
    _count = await db.scalar(
        select(func.count()).select_from(
            stmt.with_only_columns(1).order_by(None).subquery()
        )
    )

    return json_response({"count": _count})


# GET: /bond/tokens/{token_address}/holders/{account_address}
@router.get(
    "/tokens/{token_address}/holders/{account_address}",
    operation_id="RetrieveBondTokenHolder",
    response_model=HolderResponse,
    responses=get_routers_responses(InvalidParameterError, 404, 422),
)
async def retrieve_bond_token_holder(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    account_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
):
    """Retrieve one account's bond-token holder state.

    The response combines position balances, locked value, latest issuer personal information, and token-holder extra information.
    If no position exists, numeric balances are returned as zero and `modified` is null.
    The holder is not required to have a current balance.

    The issuer and token must exist, and the token must not be pending.

    Errors:
    - 400 `InvalidParameterError` (code 1): the issuer does not exist or the token is pending.
    - 404: the token is not present, failed, or not owned by the issuer.
    - 422: the `issuer-address` header is invalid.
    """

    # Validate Headers
    validate_headers(issuer_address=(issuer_address, address_is_valid_address))

    # Get Issuer
    _account = (
        await db.scalars(
            select(Account).where(Account.issuer_address == issuer_address).limit(1)
        )
    ).first()
    if _account is None:
        raise InvalidParameterError("issuer does not exist")

    # Get Token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Get Holders
    _holder = (
        (
            await db.execute(
                select(
                    IDXPosition,
                    Nullable(func.sum(IDXLockedPosition.value)),
                    Nullable(func.max(IDXLockedPosition.modified)),
                )
                .outerjoin(
                    IDXLockedPosition,
                    and_(
                        IDXLockedPosition.token_address == IDXPosition.token_address,
                        IDXLockedPosition.account_address
                        == IDXPosition.account_address,
                    ),
                )
                .where(
                    and_(
                        IDXPosition.token_address == token_address,
                        IDXPosition.account_address == account_address,
                    )
                )
                .group_by(
                    IDXPosition.token_address,
                    IDXPosition.account_address,
                    IDXLockedPosition.token_address,
                    IDXLockedPosition.account_address,
                )
                .limit(1)
            )
        )
        .tuples()
        .first()
    )

    if _holder is None:
        balance = 0
        exchange_balance = 0
        exchange_commitment = 0
        pending_transfer = 0
        locked = 0
        modified = None
    else:
        balance = _holder[0].balance
        exchange_balance = _holder[0].exchange_balance
        exchange_commitment = _holder[0].exchange_commitment
        pending_transfer = _holder[0].pending_transfer
        locked = _holder[1] if _holder[1] is not None else 0

        if _holder[0].modified is None and _holder[2] is not None:
            modified = _holder[2]
        elif _holder[0].modified is not None and _holder[2] is None:
            modified = _holder[0].modified
        else:
            assert _holder[0].modified is not None
            assert _holder[2] is not None
            modified = (
                _holder[0].modified
                if (_holder[0].modified > _holder[2])
                else _holder[2]
            )

    # Get personal information
    personal_info_default: dict[str, None] = {
        "key_manager": None,
        "name": None,
        "postal_code": None,
        "address": None,
        "email": None,
        "birth": None,
        "is_corporate": None,
        "tax_category": None,
    }
    _personal_info_record: IDXPersonalInfo | None = (
        await db.scalars(
            select(IDXPersonalInfo)
            .where(
                and_(
                    IDXPersonalInfo.account_address == account_address,
                    IDXPersonalInfo.issuer_address == issuer_address,
                )
            )
            .limit(1)
        )
    ).first()
    if _personal_info_record is None:
        _personal_info = personal_info_default
    else:
        _personal_info = _personal_info_record.personal_info

    # Get holder's extra information
    _holder_extra_info: TokenHolderExtraInfo | None = (
        await db.scalars(
            select(TokenHolderExtraInfo)
            .where(
                and_(
                    TokenHolderExtraInfo.token_address == token_address,
                    TokenHolderExtraInfo.account_address == account_address,
                )
            )
            .limit(1)
        )
    ).first()
    if _holder_extra_info is None:
        holder_extra_info = TokenHolderExtraInfo.default_extra_info
    else:
        holder_extra_info = _holder_extra_info.extra_info()

    holder = {
        "account_address": account_address,
        "personal_information": _personal_info,
        "holder_extra_info": holder_extra_info,
        "balance": balance or 0,
        "exchange_balance": exchange_balance or 0,
        "exchange_commitment": exchange_commitment or 0,
        "pending_transfer": pending_transfer or 0,
        "locked": locked,
        "total_balance": (
            (balance or 0)
            + (pending_transfer or 0)
            + locked
            + (exchange_balance or 0)
            + (exchange_commitment or 0)
        ),
        "modified": modified,
    }

    return json_response(holder)


# POST: /bond/tokens/{token_address}/holders/{account_address}/holder_extra_info
@router.post(
    "/tokens/{token_address}/holders/{account_address}/holder_extra_info",
    operation_id="RegisterBondTokenHolderExtraInfo",
    response_model=None,
    responses=get_routers_responses(
        InvalidParameterError,
        AuthorizationError,
        404,
        422,
    ),
)
async def register_bond_token_holder_extra_info(
    db: DBAsyncSession,
    request: Request,
    extra_info: RegisterHolderExtraInfoRequest,
    token_address: Annotated[str, Path()],
    account_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Create or replace issuer-managed extra information for a bond holder.

    The request creates or replaces the holder's metadata for the token.
    The account does not need to hold a current position.

    The request must authenticate and target a non-pending token owned by the issuer.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is pending.
    - 401 `AuthorizationError` (code 1): authentication fails.
    - 404: the token is not present, failed, or not owned by the issuer.
    - 422: the request or a header is invalid.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Verify that the token is issued by the issuer_address
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Insert/Update token holder's extra information
    # NOTE: Overwrite if a same record already exists.
    _holder_extra_info = TokenHolderExtraInfo()
    _holder_extra_info.token_address = token_address
    _holder_extra_info.account_address = account_address
    _holder_extra_info.external_id1_type = extra_info.external_id1_type
    _holder_extra_info.external_id1 = extra_info.external_id1
    _holder_extra_info.external_id2_type = extra_info.external_id2_type
    _holder_extra_info.external_id2 = extra_info.external_id2
    _holder_extra_info.external_id3_type = extra_info.external_id3_type
    _holder_extra_info.external_id3 = extra_info.external_id3
    await db.merge(_holder_extra_info)
    await db.commit()

    return


# POST: /bond/tokens/{token_address}/personal_info
@router.post(
    "/tokens/{token_address}/personal_info",
    operation_id="RegisterBondTokenHolderPersonalInfo",
    response_model=None,
    responses=get_routers_responses(
        InvalidParameterError,
        PersonalInfoExceedsSizeLimit,
        AuthorizationError,
        404,
        422,
        SendTransactionError,
    ),
)
async def register_bond_token_holder_personal_info(
    db: DBAsyncSession,
    request: Request,
    personal_info: RegisterPersonalInfoRequest,
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Register a holder's personal information for an issuer-owned bond.

    The request completes after the requested registration succeeds.
    Only an authenticated issuer-owned, non-pending token can be used.

    Personal information sent to the contract must fit within the configured size limit.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is pending.
    - 400 `PersonalInfoExceedsSizeLimit` (code 11): on-chain personal information exceeds the configured limit.
    - 401 `AuthorizationError` (code 1): authentication fails.
    - 404: the token is not present, failed, or not owned by the issuer.
    - 422: the request or a header is invalid.
    - 503 `SendTransactionError` (code 2): the personal-information transaction cannot be sent.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    issuer_account, _ = await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Verify that the token is issued by the issuer_address
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Register Personal Info
    input_personal_info = personal_info.model_dump(
        include={
            "key_manager",
            "name",
            "postal_code",
            "address",
            "email",
            "birth",
            "is_corporate",
            "tax_category",
        }
    )
    if personal_info.data_source == PersonalInfoDataSource.OFF_CHAIN:
        # Add off-chain personal info
        _off_personal_info = IDXPersonalInfo()
        _off_personal_info.issuer_address = issuer_address
        _off_personal_info.account_address = personal_info.account_address
        _off_personal_info.personal_info = input_personal_info
        _off_personal_info.data_source = PersonalInfoDataSourceEnum.OFF_CHAIN
        await db.merge(_off_personal_info)
        # Add personal info history
        _personal_info_history = IDXPersonalInfoHistory()
        _personal_info_history.issuer_address = issuer_address
        _personal_info_history.account_address = personal_info.account_address
        _personal_info_history.event_type = PersonalInfoEventType.REGISTER
        _personal_info_history.personal_info = input_personal_info
        db.add(_personal_info_history)
        await db.commit()
    else:
        # Check the length of personal info content
        if (
            len(json.dumps(input_personal_info).encode("utf-8"))
            > config.PERSONAL_INFO_MESSAGE_SIZE_LIMIT
        ):
            raise PersonalInfoExceedsSizeLimit

        token_contract = await IbetStraightBondContract(token_address).get()
        try:
            personal_info_contract = PersonalInfoContract(
                logger=LOG,
                issuer=issuer_account,
                contract_address=token_contract.personal_info_contract_address,
            )
            await personal_info_contract.register_info(
                account_address=personal_info.account_address,
                data=input_personal_info,
                default_value=None,
            )
        except SendTransactionError, ContractRevertError:
            raise SendTransactionError("failed to register personal information")

    return


# GET: /bond/tokens/{token_address}/personal_info/batch
@router.get(
    "/tokens/{token_address}/personal_info/batch",
    operation_id="ListAllBondTokenBatchPersonalInfoRegistration",
    response_model=ListBatchRegisterPersonalInfoUploadResponse,
    responses=get_routers_responses(InvalidParameterError, 404, 422),
)
async def list_all_bond_token_batch_personal_info_registration(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    get_query: Annotated[ListAllPersonalInfoBatchRegistrationUploadQuery, Query()],
):
    """List personal-information batch uploads for an issuer-owned bond.

    The endpoint filters uploads by processing status and supports creation-time sorting and pagination.
    Results show the current processing status for the matching issuer and token.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is pending.
    - 404: the token is not present, failed, or not owned by the issuer.
    - 422: a query or header parameter is invalid.
    """
    # Verify that the token is issued by the issuer_address
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Get a list of uploads
    stmt = select(BatchRegisterPersonalInfoUpload).where(
        BatchRegisterPersonalInfoUpload.issuer_address == issuer_address
    )

    total = await db.scalar(
        stmt.with_only_columns(func.count())
        .select_from(BatchRegisterPersonalInfoUpload)
        .order_by(None)
    )

    if get_query.status is not None:
        stmt = stmt.where(BatchRegisterPersonalInfoUpload.status == get_query.status)

    count = await db.scalar(
        stmt.with_only_columns(func.count())
        .select_from(BatchRegisterPersonalInfoUpload)
        .order_by(None)
    )

    # Sort
    if get_query.sort_order == 0:  # ASC
        stmt = stmt.order_by(BatchRegisterPersonalInfoUpload.created)
    else:  # DESC
        stmt = stmt.order_by(desc(BatchRegisterPersonalInfoUpload.created))

    # Pagination
    if get_query.limit is not None:
        stmt = stmt.limit(get_query.limit)
    if get_query.offset is not None:
        stmt = stmt.offset(get_query.offset)

    _upload_list: Sequence[BatchRegisterPersonalInfoUpload] = (
        await db.scalars(stmt)
    ).all()

    uploads: list[dict[str, Any]] = []
    for _upload in _upload_list:
        if _upload.created is None:
            continue
        created_utc = pytz.timezone("UTC").localize(_upload.created)
        uploads.append(
            {
                "batch_id": _upload.upload_id,
                "status": _upload.status,
                "created": created_utc.astimezone(local_tz).isoformat(),
            }
        )

    return json_response(
        {
            "result_set": {
                "count": count,
                "offset": get_query.offset,
                "limit": get_query.limit,
                "total": total,
            },
            "uploads": uploads,
        }
    )


# POST: /bond/tokens/{token_address}/personal_info/batch
@router.post(
    "/tokens/{token_address}/personal_info/batch",
    operation_id="InitiateBondTokenBatchPersonalInfoRegistration",
    response_model=BatchRegisterPersonalInfoUploadResponse,
    responses=get_routers_responses(
        InvalidParameterError,
        BatchPersonalInfoRegistrationValidationError,
        AuthorizationError,
        404,
        422,
    ),
)
async def initiate_bond_token_batch_personal_info_registration(
    db: DBAsyncSession,
    request: Request,
    personal_info_list: List[RegisterPersonalInfoRequest],
    token_address: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Queue holder personal information for asynchronous batch registration.

    The request accepts the batch after validating all entries and returns its batch identifier.
    Poll the batch-status endpoint with the returned identifier to monitor progress and item results.
    Only an authenticated issuer-owned, non-pending token can be queued.

    The list must be nonempty, and on-chain item JSON must fit within the configured message limit.

    Errors:
    - 400 `InvalidParameterError` (code 1): the list is empty or the token is pending.
    - 400 `BatchPersonalInfoRegistrationValidationError` (code 12): an on-chain item exceeds the personal-information limit.
    - 401 `AuthorizationError` (code 1): authentication fails.
    - 404: the token is not present, failed, or not owned by the issuer.
    - 422: the request or a header is invalid.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Verify that the token is issued by the issuer_address
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")
    if len(personal_info_list) == 0:
        raise InvalidParameterError("personal information list must not be empty")

    batch_id = str(uuid.uuid4())
    batch = BatchRegisterPersonalInfoUpload()
    batch.upload_id = batch_id
    batch.issuer_address = issuer_address
    batch.token_address = token_address
    batch.status = BatchRegisterPersonalInfoUploadStatus.PENDING
    db.add(batch)

    errs: list[RecordErrorDetail] = []
    bulk_register_record_list: list[BatchRegisterPersonalInfo] = []

    for i, personal_info in enumerate(personal_info_list):
        bulk_register_record = BatchRegisterPersonalInfo()
        bulk_register_record.upload_id = batch_id
        bulk_register_record.token_address = token_address
        bulk_register_record.account_address = personal_info.account_address
        bulk_register_record.status = 0
        bulk_register_record.personal_info = personal_info.model_dump()

        # Check the length of personal info content
        if (
            personal_info.data_source == PersonalInfoDataSource.ON_CHAIN
            and len(json.dumps(bulk_register_record.personal_info).encode("utf-8"))
            > config.PERSONAL_INFO_MESSAGE_SIZE_LIMIT
        ):
            errs.append(
                RecordErrorDetail(
                    row_num=i,
                    error_reason="PersonalInfoExceedsSizeLimit",
                )
            )

        if not errs:
            bulk_register_record_list.append(bulk_register_record)

    if len(errs) > 0:
        raise BatchPersonalInfoRegistrationValidationError(
            detail=InvalidUploadErrorDetail(record_error_details=errs)
        )

    db.add_all(bulk_register_record_list)

    await db.commit()

    assert batch.created is not None
    return json_response(
        {
            "batch_id": batch_id,
            "status": batch.status,
            "created": pytz.timezone("UTC")
            .localize(batch.created)
            .astimezone(local_tz)
            .isoformat(),
        }
    )


# GET: /bond/tokens/{token_address}/personal_info/batch/{batch_id}
@router.get(
    "/tokens/{token_address}/personal_info/batch/{batch_id}",
    operation_id="RetrieveBondTokenPersonalInfoBatchRegistrationStatus",
    response_model=GetBatchRegisterPersonalInfoResponse,
    responses=get_routers_responses(404, 422),
)
async def retrieve_bond_token_personal_info_batch_registration_status(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    batch_id: Annotated[str, Path()],
    issuer_address: Annotated[str, Header()],
):
    """Retrieve one personal-information registration batch and its item results.

    The endpoint returns the current aggregate status and each record's submitted personal-information fields.
    Poll this endpoint until the batch is marked as processed.

    The batch identifier must belong to the supplied issuer.

    Errors:
    - 404: no matching batch exists for the issuer.
    - 422: a path parameter or the `issuer-address` header is invalid.
    """

    # Validate Headers
    validate_headers(issuer_address=(issuer_address, address_is_valid_address))

    # Upload Existence Check
    batch: Optional[BatchRegisterPersonalInfoUpload] = (
        await db.scalars(
            select(BatchRegisterPersonalInfoUpload)
            .where(
                and_(
                    BatchRegisterPersonalInfoUpload.upload_id == batch_id,
                    BatchRegisterPersonalInfoUpload.issuer_address == issuer_address,
                )
            )
            .limit(1)
        )
    ).first()
    if batch is None:
        raise HTTPException(status_code=404, detail="batch not found")

    # Get Batch Records
    record_list: Sequence[BatchRegisterPersonalInfo] = (
        await db.scalars(
            select(BatchRegisterPersonalInfo).where(
                and_(
                    BatchRegisterPersonalInfo.upload_id == batch_id,
                    BatchRegisterPersonalInfo.token_address == token_address,
                )
            )
        )
    ).all()

    return json_response(
        {
            "status": batch.status,
            "results": [
                {
                    "status": record.status,
                    "account_address": record.account_address,
                    "key_manager": record.personal_info.get("key_manager"),
                    "name": record.personal_info.get("name"),
                    "postal_code": record.personal_info.get("postal_code"),
                    "address": record.personal_info.get("address"),
                    "email": record.personal_info.get("email"),
                    "birth": record.personal_info.get("birth"),
                    "is_corporate": record.personal_info.get("is_corporate"),
                    "tax_category": record.personal_info.get("tax_category"),
                }
                for record in record_list
            ],
        }
    )


# GET: /bond/tokens/{token_address}/lock_events
@router.get(
    "/tokens/{token_address}/lock_events",
    operation_id="ListBondTokenLockUnlockEvents",
    response_model=ListAllTokenLockEventsResponse,
    responses=get_routers_responses(422),
)
async def list_bond_token_lock_unlock_events(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    request_query: Annotated[ListAllTokenLockEventsQuery, Query()],
    issuer_address: Annotated[Optional[str], Header()] = None,
):
    """List lock and unlock events for a bond token.

    The endpoint combines lock and unlock records, supports event and address filters, deterministic sorting, and pagination.

    Errors:
    - 422: a query parameter or optional `issuer-address` header is invalid.
    """

    # Validate Headers
    validate_headers(issuer_address=(issuer_address, address_is_valid_address))

    # Base query
    stmt_lock = (
        select(
            literal(value=LockEventCategory.Lock.value, type_=String).label("category"),
            literal(0).label("source_event_order"),
            IDXLock.id.label("source_event_id"),
            IDXLock.is_forced.label("is_forced"),
            IDXLock.transaction_hash.label("transaction_hash"),
            IDXLock.msg_sender.label("msg_sender"),
            IDXLock.token_address.label("token_address"),
            IDXLock.lock_address.label("lock_address"),
            IDXLock.account_address.label("account_address"),
            null().label("recipient_address"),
            IDXLock.value.label("value"),
            IDXLock.data.label("data"),
            IDXLock.block_timestamp.label("block_timestamp"),
            Token.issuer_address.label("issuer_address"),
            Token.type.label("token_type"),
        )
        .join(Token, IDXLock.token_address == Token.token_address)
        .where(
            and_(
                Token.type == TokenType.IBET_STRAIGHT_BOND,
                Token.token_address == token_address,
                Token.token_status != TokenStatus.FAILED,
            )
        )
    )
    if issuer_address is not None:
        stmt_lock = stmt_lock.where(Token.issuer_address == issuer_address)

    stmt_unlock = (
        select(
            literal(value=LockEventCategory.Unlock.value, type_=String).label(
                "category"
            ),
            literal(1).label("source_event_order"),
            IDXUnlock.id.label("source_event_id"),
            IDXUnlock.is_forced.label("is_forced"),
            IDXUnlock.transaction_hash.label("transaction_hash"),
            IDXUnlock.msg_sender.label("msg_sender"),
            IDXUnlock.token_address.label("token_address"),
            IDXUnlock.lock_address.label("lock_address"),
            IDXUnlock.account_address.label("account_address"),
            IDXUnlock.recipient_address.label("recipient_address"),
            IDXUnlock.value.label("value"),
            IDXUnlock.data.label("data"),
            IDXUnlock.block_timestamp.label("block_timestamp"),
            Token.issuer_address.label("issuer_address"),
            Token.type.label("token_type"),
        )
        .join(Token, IDXUnlock.token_address == Token.token_address)
        .where(
            and_(
                Token.type == TokenType.IBET_STRAIGHT_BOND,
                Token.token_address == token_address,
                Token.token_status != TokenStatus.FAILED,
            )
        )
    )
    if issuer_address is not None:
        stmt_unlock = stmt_unlock.where(Token.issuer_address == issuer_address)

    lock_total = await db.scalar(
        select(func.count()).select_from(stmt_lock.subquery()).order_by(None)
    )
    unlock_total = await db.scalar(
        select(func.count()).select_from(stmt_unlock.subquery()).order_by(None)
    )
    total = (lock_total or 0) + (unlock_total or 0)

    # Filter
    match request_query.category:
        case LockEventCategory.Lock.value:
            all_lock_event_alias = aliased(stmt_lock.subquery("all_lock_event"))
        case LockEventCategory.Unlock.value:
            all_lock_event_alias = aliased(stmt_unlock.subquery("all_lock_event"))
        case _:
            all_lock_event_alias = aliased(
                stmt_lock.union_all(stmt_unlock).subquery("all_lock_event")
            )
    stmt = select(all_lock_event_alias)

    if request_query.msg_sender is not None:
        stmt = stmt.where(all_lock_event_alias.c.msg_sender == request_query.msg_sender)
    if request_query.account_address is not None:
        stmt = stmt.where(
            all_lock_event_alias.c.account_address == request_query.account_address
        )
    if request_query.lock_address is not None:
        stmt = stmt.where(
            all_lock_event_alias.c.lock_address == request_query.lock_address
        )
    if request_query.recipient_address is not None:
        stmt = stmt.where(
            all_lock_event_alias.c.recipient_address == request_query.recipient_address
        )

    count = await db.scalar(
        stmt.with_only_columns(func.count())
        .select_from(all_lock_event_alias)
        .order_by(None)
    )

    # Sort
    match request_query.sort_item:
        case ListAllTokenLockEventsSortItem.account_address:
            sort_attr = all_lock_event_alias.c.account_address
        case ListAllTokenLockEventsSortItem.lock_address:
            sort_attr = all_lock_event_alias.c.lock_address
        case ListAllTokenLockEventsSortItem.recipient_address:
            sort_attr = all_lock_event_alias.c.recipient_address
        case ListAllTokenLockEventsSortItem.value:
            sort_attr = all_lock_event_alias.c.value
        case _:
            sort_attr = all_lock_event_alias.c.block_timestamp

    if request_query.sort_order == 0:  # ASC
        stmt = stmt.order_by(sort_attr)
        if (
            request_query.sort_item
            == ListAllTokenLockEventsSortItem.block_timestamp.value
        ):
            stmt = stmt.order_by(
                all_lock_event_alias.c.source_event_order,
                all_lock_event_alias.c.source_event_id,
            )
    else:  # DESC
        stmt = stmt.order_by(desc(sort_attr))
        if (
            request_query.sort_item
            == ListAllTokenLockEventsSortItem.block_timestamp.value
        ):
            stmt = stmt.order_by(
                desc(all_lock_event_alias.c.source_event_order),
                desc(all_lock_event_alias.c.source_event_id),
            )

    if request_query.sort_item != ListAllTokenLockEventsSortItem.block_timestamp.value:
        # NOTE: Set secondary sort for consistent results
        stmt = stmt.order_by(
            desc(column(ListAllTokenLockEventsSortItem.block_timestamp.value))
        )

    # Pagination
    if request_query.offset is not None:
        stmt = stmt.offset(request_query.offset)
    if request_query.limit is not None:
        stmt = stmt.limit(request_query.limit)

    lock_events = (await db.execute(stmt)).tuples().all()

    resp_data: list[dict[str, Any]] = []
    for lock_event in lock_events:
        bond_contract = await IbetStraightBondContract(lock_event.token_address).get()
        block_timestamp_utc = pytz.timezone("UTC").localize(lock_event.block_timestamp)
        resp_data.append(
            {
                "category": lock_event.category,
                "is_forced": lock_event.is_forced,
                "transaction_hash": lock_event.transaction_hash,
                "msg_sender": lock_event.msg_sender,
                "issuer_address": lock_event.issuer_address,
                "token_address": lock_event.token_address,
                "token_type": lock_event.token_type,
                "token_name": bond_contract.name,
                "lock_address": lock_event.lock_address,
                "account_address": lock_event.account_address,
                "recipient_address": lock_event.recipient_address,
                "value": lock_event.value,
                "data": lock_event.data,
                "block_timestamp": block_timestamp_utc.astimezone(local_tz).isoformat(),
            }
        )

    data = {
        "result_set": {
            "count": count,
            "offset": request_query.offset,
            "limit": request_query.limit,
            "total": total,
        },
        "events": resp_data,
    }
    return json_response(data)


# POST: /bond/transfers
@router.post(
    "/transfers",
    operation_id="TransferBondTokenOwnership",
    response_model=None,
    responses=get_routers_responses(
        InvalidParameterError,
        AuthorizationError,
        422,
        SendTransactionError,
    ),
)
async def transfer_bond_token_ownership(
    db: DBAsyncSession,
    request: Request,
    token: IbetStraightBondTransfer,
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Force-transfer bond-token ownership.

    The request completes after the forced transfer succeeds.
    The result may not appear in the transfer-history endpoint immediately.
    Only an issuer-owned, non-pending token can be transferred.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is absent, failed, not issuer-owned, or pending.
    - 401 `AuthorizationError` (code 1): authentication fails.
    - 422: the request or a header is invalid.
    - 503 `SendTransactionError` (code 2): the transaction cannot be sent.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    _account, decrypt_password = await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Get private key
    keyfile_json = _account.keyfile
    private_key = _decode_private_key(keyfile_json, decrypt_password)

    # Verify that the token is issued by the issuer_address
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token.token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise InvalidParameterError("token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    try:
        await IbetStraightBondContract(token.token_address).forced_transfer(
            tx_params=ForcedTransferParams(**token.model_dump()),
            tx_sender=issuer_address,
            tx_sender_key=private_key,
        )
    except SendTransactionError, ContractRevertError:
        raise SendTransactionError("failed to send transaction")

    return


# GET: /bond/transfers/{token_address}
@router.get(
    "/transfers/{token_address}",
    operation_id="ListBondTokenTransferHistory",
    response_model=TransferHistoryResponse,
    responses=get_routers_responses(InvalidParameterError, 404, 422),
)
async def list_bond_token_transfer_history(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    query: Annotated[ListTransferHistoryQuery, Query()],
):
    """List a bond token's transfer history.

    The endpoint supports address, time, amount, source-event, and event-data filters with sorting and pagination.
    Available personal information for the sender and recipient is included.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is pending.
    - 404: the token is not present or failed.
    - 422: a query parameter is invalid.
    """
    # Check if the token has been issued
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Get transfer history
    from_address_personal_info = aliased(IDXPersonalInfo)
    to_address_personal_info = aliased(IDXPersonalInfo)
    stmt = (
        select(
            IDXTransfer,
            Nullable(from_address_personal_info),
            Nullable(to_address_personal_info),
        )
        .outerjoin(
            from_address_personal_info,
            and_(
                from_address_personal_info.issuer_address == _token.issuer_address,
                IDXTransfer.from_address == from_address_personal_info.account_address,
            ),
        )
        .outerjoin(
            to_address_personal_info,
            and_(
                to_address_personal_info.issuer_address == _token.issuer_address,
                IDXTransfer.to_address == to_address_personal_info.account_address,
            ),
        )
        .where(IDXTransfer.token_address == token_address)
    )
    total = await db.scalar(
        stmt.with_only_columns(func.count()).select_from(IDXTransfer).order_by(None)
    )

    # Filter
    if query.block_timestamp_from is not None:
        stmt = stmt.where(
            IDXTransfer.block_timestamp
            >= local_tz.localize(query.block_timestamp_from)
            .astimezone(UTC)
            .replace(tzinfo=None)
        )
    if query.block_timestamp_to is not None:
        stmt = stmt.where(
            IDXTransfer.block_timestamp
            <= local_tz.localize(query.block_timestamp_to)
            .astimezone(UTC)
            .replace(tzinfo=None)
        )
    if query.from_address is not None:
        stmt = stmt.where(IDXTransfer.from_address == query.from_address)
    if query.to_address is not None:
        stmt = stmt.where(IDXTransfer.to_address == query.to_address)
    if query.from_address_name:
        stmt = stmt.where(
            from_address_personal_info._personal_info["name"]  # type: ignore
            .as_string()
            .like("%" + query.from_address_name + "%")
        )
    if query.to_address_name:
        stmt = stmt.where(
            to_address_personal_info._personal_info["name"]  # type: ignore
            .as_string()
            .like("%" + query.to_address_name + "%")
        )
    if query.amount is not None and query.amount_operator is not None:
        match query.amount_operator:
            case ValueOperator.EQUAL:
                stmt = stmt.where(IDXTransfer.amount == query.amount)
            case ValueOperator.GTE:
                stmt = stmt.where(IDXTransfer.amount >= query.amount)
            case ValueOperator.LTE:
                stmt = stmt.where(IDXTransfer.amount <= query.amount)
    if query.source_event is not None:
        stmt = stmt.where(IDXTransfer.source_event == query.source_event)
    if query.data is not None:
        stmt = stmt.where(cast(IDXTransfer.data, String).like("%" + query.data + "%"))
    if query.message is not None:
        stmt = stmt.where(IDXTransfer.message == query.message)
    count = await db.scalar(
        stmt.with_only_columns(func.count()).select_from(IDXTransfer).order_by(None)
    )

    # Sort
    match query.sort_item:
        case ListTransferHistorySortItem.FROM_ADDRESS:
            sort_attr = IDXTransfer.from_address
        case ListTransferHistorySortItem.TO_ADDRESS:
            sort_attr = IDXTransfer.to_address
        case ListTransferHistorySortItem.FROM_ADDRESS_NAME:
            sort_attr = from_address_personal_info._personal_info["name"].as_string()  # type: ignore
        case ListTransferHistorySortItem.TO_ADDRESS_NAME:
            sort_attr = to_address_personal_info._personal_info["name"].as_string()  # type: ignore
        case ListTransferHistorySortItem.AMOUNT:
            sort_attr = IDXTransfer.amount
        case _:
            sort_attr = IDXTransfer.block_timestamp

    if query.sort_order == 0:  # ASC
        stmt = stmt.order_by(sort_attr)
        if query.sort_item == ListTransferHistorySortItem.BLOCK_TIMESTAMP:
            stmt = stmt.order_by(IDXTransfer.id)
    else:  # DESC
        stmt = stmt.order_by(desc(sort_attr))
        if query.sort_item == ListTransferHistorySortItem.BLOCK_TIMESTAMP:
            stmt = stmt.order_by(desc(IDXTransfer.id))
    if query.sort_item != ListTransferHistorySortItem.BLOCK_TIMESTAMP:
        # NOTE: Set secondary sort for consistent results
        stmt = stmt.order_by(desc(IDXTransfer.block_timestamp))

    # Pagination
    if query.limit is not None:
        stmt = stmt.limit(query.limit)
    if query.offset is not None:
        stmt = stmt.offset(query.offset)

    _transfers: Sequence[
        tuple[IDXTransfer, IDXPersonalInfo | None, IDXPersonalInfo | None]
    ] = (await db.execute(stmt)).tuples().all()

    transfer_history: list[dict[str, Any]] = []
    for _transfer, _from_address_personal_info, _to_address_personal_info in _transfers:
        if _transfer.block_timestamp is None:
            continue
        block_timestamp_utc = pytz.timezone("UTC").localize(_transfer.block_timestamp)
        transfer_history.append(
            {
                "transaction_hash": _transfer.transaction_hash,
                "token_address": token_address,
                "from_address": _transfer.from_address,
                "from_address_personal_information": (
                    _from_address_personal_info.personal_info
                    if _from_address_personal_info is not None
                    else None
                ),
                "to_address": _transfer.to_address,
                "to_address_personal_information": (
                    _to_address_personal_info.personal_info
                    if _to_address_personal_info is not None
                    else None
                ),
                "amount": _transfer.amount,
                "source_event": _transfer.source_event,
                "data": _transfer.data,
                "block_timestamp": block_timestamp_utc.astimezone(local_tz).isoformat(),
            }
        )

    return json_response(
        {
            "result_set": {
                "count": count,
                "offset": query.offset,
                "limit": query.limit,
                "total": total,
            },
            "transfer_history": transfer_history,
        }
    )


# GET: /bond/transfer_approvals
@router.get(
    "/transfer_approvals",
    operation_id="ListAllBondTokenTransferApprovalHistory",
    response_model=TransferApprovalsResponse,
    responses=get_routers_responses(422),
)
async def list_all_bond_token_transfer_approval_history(
    db: DBAsyncSession,
    get_query: Annotated[ListTransferApprovalHistoryQuery, Query()],
    issuer_address: Annotated[Optional[str], Header()] = None,
):
    """List aggregate transfer-approval counts by issuer and bond token.

    The response includes unapproved, escrow-finished, transferred, and canceled counts.
    It supports optional issuer filtering and pagination.

    Errors:
    - 422: a query parameter or optional `issuer-address` header is invalid.
    """
    # Create a subquery for 'status' added IDXTransferApproval
    subquery = aliased(
        IDXTransferApproval,
        select(
            IDXTransferApproval,
            TransferApprovalHistory,
            case(
                (
                    and_(
                        IDXTransferApproval.escrow_finished == True,
                        IDXTransferApproval.transfer_approved == None,
                        TransferApprovalHistory.operation_type == None,
                    ),
                    1,
                ),  # EscrowFinish(escrow_finished)
                (
                    and_(
                        IDXTransferApproval.transfer_approved == None,
                        TransferApprovalHistory.operation_type
                        == TransferApprovalOperationType.APPROVE.value,
                    ),
                    2,
                ),  # Approve(operation completed, event synchronizing)
                (
                    IDXTransferApproval.transfer_approved == True,
                    2,
                ),  # Approve(transferred)
                (
                    and_(
                        IDXTransferApproval.cancelled == None,
                        TransferApprovalHistory.operation_type
                        == TransferApprovalOperationType.CANCEL.value,
                    ),
                    3,
                ),  # Cancel(operation completed, event synchronizing)
                (IDXTransferApproval.cancelled == True, 3),  # Cancel(canceled)
                else_=0,  # ApplyFor(unapproved)
            ).label("status"),
        )
        .outerjoin(
            TransferApprovalHistory,
            and_(
                IDXTransferApproval.token_address
                == TransferApprovalHistory.token_address,
                IDXTransferApproval.exchange_address
                == TransferApprovalHistory.exchange_address,
                IDXTransferApproval.application_id
                == TransferApprovalHistory.application_id,
            ),
        )
        .subquery(),
    )

    # Get transfer approval history
    stmt = (
        select(
            Token.issuer_address,
            subquery.token_address,
            func.count(subquery.id),
            func.count(case((literal_column("status") == 0, 1))),
            func.count(case((literal_column("status") == 1, 1))),
            func.count(case((literal_column("status") == 2, 1))),
            func.count(case((literal_column("status") == 3, 1))),
        )
        .join(Token, subquery.token_address == Token.token_address)
        .where(
            and_(
                Token.type == TokenType.IBET_STRAIGHT_BOND,
                Token.token_status != TokenStatus.FAILED,
            )
        )
    )
    if issuer_address is not None:
        stmt = stmt.where(Token.issuer_address == issuer_address)

    stmt = stmt.group_by(Token.issuer_address, subquery.token_address).order_by(
        Token.issuer_address, subquery.token_address
    )

    total = await db.scalar(
        select(func.count()).select_from(
            stmt.with_only_columns(1).order_by(None).subquery()
        )
    )

    # NOTE: Because no filtering is performed, `total` and `count` have the same value.
    count = await db.scalar(
        select(func.count()).select_from(
            stmt.with_only_columns(1).order_by(None).subquery()
        )
    )

    # Pagination
    if get_query.limit is not None:
        stmt = stmt.limit(get_query.limit)
    if get_query.offset is not None:
        stmt = stmt.offset(get_query.offset)

    _transfer_approvals = (await db.execute(stmt)).tuples().all()

    transfer_approvals: list[dict[str, Any]] = []
    for (
        issuer_address,
        token_address,
        application_count,
        unapproved_count,
        escrow_finished_count,
        transferred_count,
        canceled_count,
    ) in _transfer_approvals:
        transfer_approvals.append(
            {
                "issuer_address": issuer_address,
                "token_address": token_address,
                "application_count": application_count,
                "unapproved_count": unapproved_count,
                "escrow_finished_count": escrow_finished_count,
                "transferred_count": transferred_count,
                "canceled_count": canceled_count,
            }
        )

    return json_response(
        {
            "result_set": {
                "count": count,
                "offset": get_query.offset,
                "limit": get_query.limit,
                "total": total,
            },
            "transfer_approvals": transfer_approvals,
        }
    )


# GET: /bond/transfer_approvals/{token_address}
@router.get(
    "/transfer_approvals/{token_address}",
    operation_id="ListSpecificBondTokenTransferApprovalHistory",
    response_model=TransferApprovalHistoryResponse,
    responses=get_routers_responses(InvalidParameterError, 404, 422),
)
async def list_specific_bond_token_transfer_approval_history(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    get_query: Annotated[ListSpecificTokenTransferApprovalHistoryQuery, Query()],
):
    """List transfer-approval applications and their derived status for one bond.

    The response includes application state, operation history, and available personal information.
    It supports detailed filtering, deterministic sorting, and pagination.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is pending.
    - 404: the token is not present or failed.
    - 422: a query parameter is invalid.
    """
    # Get token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Create a subquery for 'status' added IDXTransferApproval
    subquery = aliased(
        IDXTransferApproval,
        select(
            IDXTransferApproval,
            Nullable(TransferApprovalHistory),
            case(
                (
                    and_(
                        IDXTransferApproval.escrow_finished == True,
                        IDXTransferApproval.transfer_approved == None,
                        TransferApprovalHistory.operation_type == None,
                    ),
                    1,
                ),  # EscrowFinish(escrow_finished)
                (
                    and_(
                        IDXTransferApproval.transfer_approved == None,
                        TransferApprovalHistory.operation_type
                        == TransferApprovalOperationType.APPROVE.value,
                    ),
                    2,
                ),  # Approve(operation completed, event synchronizing)
                (
                    IDXTransferApproval.transfer_approved == True,
                    2,
                ),  # Approve(transferred)
                (
                    and_(
                        IDXTransferApproval.cancelled == None,
                        TransferApprovalHistory.operation_type
                        == TransferApprovalOperationType.CANCEL.value,
                    ),
                    3,
                ),  # Cancel(operation completed, event synchronizing)
                (IDXTransferApproval.cancelled == True, 3),  # Cancel(canceled)
                else_=0,  # ApplyFor(unapproved)
            ).label("status"),
        )
        .outerjoin(
            TransferApprovalHistory,
            and_(
                IDXTransferApproval.token_address
                == TransferApprovalHistory.token_address,
                IDXTransferApproval.exchange_address
                == TransferApprovalHistory.exchange_address,
                IDXTransferApproval.application_id
                == TransferApprovalHistory.application_id,
            ),
        )
        .subquery(),
    )

    # Get transfer approval history
    from_address_personal_info = aliased(IDXPersonalInfo)
    to_address_personal_info = aliased(IDXPersonalInfo)
    stmt = (
        select(
            subquery,
            literal_column("status", type_=Integer),
            # Snapshot Personal Information
            Nullable(TransferApprovalHistory.from_address_personal_info),
            Nullable(TransferApprovalHistory.to_address_personal_info),
            # Latest Personal Information
            Nullable(from_address_personal_info),
            Nullable(to_address_personal_info),
        )
        .join(Token, subquery.token_address == Token.token_address)
        .outerjoin(
            TransferApprovalHistory,
            and_(
                TransferApprovalHistory.token_address == token_address,
                subquery.token_address == TransferApprovalHistory.token_address,
                subquery.exchange_address == TransferApprovalHistory.exchange_address,
                subquery.application_id == TransferApprovalHistory.application_id,
            ),
        )
        .outerjoin(
            from_address_personal_info,
            and_(
                Token.issuer_address == from_address_personal_info.issuer_address,
                subquery.from_address == from_address_personal_info.account_address,
            ),
        )
        .outerjoin(
            to_address_personal_info,
            and_(
                Token.issuer_address == to_address_personal_info.issuer_address,
                subquery.to_address == to_address_personal_info.account_address,
            ),
        )
        .where(subquery.token_address == token_address)
    )

    total = await db.scalar(
        select(func.count()).select_from(
            stmt.with_only_columns(1).order_by(None).subquery()
        )
    )

    # Search Filter
    # - Datetimes are stored as naive UTC. Interpret inputs in config.TZ.
    for field, value, is_lower_bound in (
        (subquery.application_datetime, get_query.application_datetime_from, True),
        (subquery.application_datetime, get_query.application_datetime_to, False),
        (subquery.approval_datetime, get_query.approval_datetime_from, True),
        (subquery.approval_datetime, get_query.approval_datetime_to, False),
    ):
        if value is not None:
            utc_value = local_tz.localize(value).astimezone(UTC).replace(tzinfo=None)
            stmt = stmt.where(
                field >= utc_value if is_lower_bound else field <= utc_value
            )

    for name, snapshot, latest in (
        (
            get_query.from_address_name,
            TransferApprovalHistory.from_address_personal_info,
            from_address_personal_info._personal_info,  # type: ignore[reportPrivateUsage]
        ),
        (
            get_query.to_address_name,
            TransferApprovalHistory.to_address_personal_info,
            to_address_personal_info._personal_info,  # type: ignore[reportPrivateUsage]
        ),
    ):
        if name:
            # JSON null and SQL NULL both deserialize to None. Only fall back
            # when the entire snapshot is absent, not when its name is missing.
            response_name = case(
                (
                    or_(snapshot.is_(None), cast(snapshot, String) == "null"),
                    latest["name"].as_string(),
                ),
                else_=snapshot["name"].as_string(),
            )
            stmt = stmt.where(response_name.like("%" + name + "%"))

    if get_query.amount is not None and get_query.amount_operator is not None:
        match get_query.amount_operator:
            case ValueOperator.EQUAL:
                stmt = stmt.where(subquery.amount == get_query.amount)
            case ValueOperator.GTE:
                stmt = stmt.where(subquery.amount >= get_query.amount)
            case ValueOperator.LTE:
                stmt = stmt.where(subquery.amount <= get_query.amount)
    if get_query.ids is not None:
        stmt = stmt.where(subquery.id.in_(get_query.ids))
    if get_query.from_address is not None:
        stmt = stmt.where(subquery.from_address == get_query.from_address)
    if get_query.to_address is not None:
        stmt = stmt.where(subquery.to_address == get_query.to_address)
    if get_query.status is not None:
        stmt = stmt.where(literal_column("status").in_(get_query.status))

    count = await db.scalar(
        select(func.count()).select_from(
            stmt.with_only_columns(1).order_by(None).subquery()
        )
    )

    # Sort
    match get_query.sort_item:
        case ListTransferApprovalHistorySortItem.ID:
            sort_attr = subquery.id
        case ListTransferApprovalHistorySortItem.EXCHANGE_ADDRESS:
            sort_attr = subquery.exchange_address
        case ListTransferApprovalHistorySortItem.APPLICATION_ID:
            sort_attr = subquery.application_id
        case ListTransferApprovalHistorySortItem.FROM_ADDRESS:
            sort_attr = subquery.from_address
        case ListTransferApprovalHistorySortItem.TO_ADDRESS:
            sort_attr = subquery.to_address
        case ListTransferApprovalHistorySortItem.AMOUNT:
            sort_attr = subquery.amount
        case ListTransferApprovalHistorySortItem.APPLICATION_DATETIME:
            sort_attr = subquery.application_datetime
        case ListTransferApprovalHistorySortItem.APPROVAL_DATETIME:
            sort_attr = subquery.approval_datetime
        case _:
            sort_attr = literal_column("status", type_=Integer)

    if get_query.sort_order == 0:  # ASC
        stmt = stmt.order_by(sort_attr)
    else:  # DESC
        stmt = stmt.order_by(sort_attr.desc())
    if get_query.sort_item != IDXTransferApprovalsSortItem.ID:
        # NOTE: Set secondary sort for consistent results
        stmt = stmt.order_by(desc(subquery.id))

    # Pagination
    if get_query.limit is not None:
        stmt = stmt.limit(get_query.limit)
    if get_query.offset is not None:
        stmt = stmt.offset(get_query.offset)

    _transfer_approvals: Sequence[
        tuple[
            IDXTransferApproval,
            int,
            dict[str, Any] | None,
            dict[str, Any] | None,
            IDXPersonalInfo | None,
            IDXPersonalInfo | None,
        ]
    ] = (await db.execute(stmt)).tuples().all()

    transfer_approval_history: list[dict[str, Any]] = []
    for (
        _transfer_approval,
        status,
        _from_address_snapshot_personal_info,
        _to_address_snapshot_personal_info,
        _from_address_latest_personal_info,
        _to_address_latest_personal_info,
    ) in _transfer_approvals:
        if status == 2:
            transfer_approved = True
            cancelled = False
        elif status == 3:
            transfer_approved = False
            cancelled = True
        else:
            transfer_approved = False
            cancelled = False

        escrow_finished = False
        if _transfer_approval.exchange_address != config.ZERO_ADDRESS:
            if _transfer_approval.escrow_finished is True:
                escrow_finished = True

        if _transfer_approval.exchange_address != config.ZERO_ADDRESS:
            issuer_cancelable = False
        else:
            issuer_cancelable = True

        if _transfer_approval.application_datetime is None:
            continue
        application_datetime_utc = pytz.timezone("UTC").localize(
            _transfer_approval.application_datetime
        )
        application_datetime = application_datetime_utc.astimezone(local_tz).isoformat()

        if _transfer_approval.application_blocktimestamp is None:
            continue
        application_blocktimestamp_utc = pytz.timezone("UTC").localize(
            _transfer_approval.application_blocktimestamp
        )
        application_blocktimestamp = application_blocktimestamp_utc.astimezone(
            local_tz
        ).isoformat()

        if _transfer_approval.approval_datetime is not None:
            approval_datetime_utc = pytz.timezone("UTC").localize(
                _transfer_approval.approval_datetime
            )
            approval_datetime = approval_datetime_utc.astimezone(local_tz).isoformat()
        else:
            approval_datetime = None

        if _transfer_approval.approval_blocktimestamp is not None:
            approval_blocktimestamp_utc = pytz.timezone("UTC").localize(
                _transfer_approval.approval_blocktimestamp
            )
            approval_blocktimestamp = approval_blocktimestamp_utc.astimezone(
                local_tz
            ).isoformat()
        else:
            approval_blocktimestamp = None

        if _transfer_approval.cancellation_blocktimestamp is not None:
            cancellation_blocktimestamp_utc = pytz.timezone("UTC").localize(
                _transfer_approval.cancellation_blocktimestamp
            )
            cancellation_blocktimestamp = cancellation_blocktimestamp_utc.astimezone(
                local_tz
            ).isoformat()
        else:
            cancellation_blocktimestamp = None

        from_address_personal_info = (
            _from_address_snapshot_personal_info
            if _from_address_snapshot_personal_info is not None
            else (
                _from_address_latest_personal_info.personal_info
                if _from_address_latest_personal_info is not None
                else None
            )
        )
        to_address_personal_info = (
            _to_address_snapshot_personal_info
            if _to_address_snapshot_personal_info is not None
            else (
                _to_address_latest_personal_info.personal_info
                if _to_address_latest_personal_info is not None
                else None
            )
        )
        transfer_approval_history.append(
            {
                "id": _transfer_approval.id,
                "token_address": token_address,
                "exchange_address": _transfer_approval.exchange_address,
                "application_id": _transfer_approval.application_id,
                "from_address": _transfer_approval.from_address,
                "to_address": _transfer_approval.to_address,
                "amount": _transfer_approval.amount,
                "application_datetime": application_datetime,
                "application_blocktimestamp": application_blocktimestamp,
                "approval_datetime": approval_datetime,
                "approval_blocktimestamp": approval_blocktimestamp,
                "cancellation_blocktimestamp": cancellation_blocktimestamp,
                "cancelled": cancelled,
                "escrow_finished": escrow_finished,
                "transfer_approved": transfer_approved,
                "status": status,
                "issuer_cancelable": issuer_cancelable,
                "from_address_personal_information": from_address_personal_info,
                "to_address_personal_information": to_address_personal_info,
            }
        )

    return json_response(
        {
            "result_set": {
                "count": count,
                "offset": get_query.offset,
                "limit": get_query.limit,
                "total": total,
            },
            "transfer_approval_history": transfer_approval_history,
        }
    )


# POST: /bond/transfer_approvals/{token_address}/{id}
@router.post(
    "/transfer_approvals/{token_address}/{id}",
    operation_id="UpdateBondTokenTransferApprovalStatus",
    responses=get_routers_responses(
        ContractRevertError,
        InvalidParameterError,
        OperationNotAllowedStateError,
        AuthorizationError,
        404,
        422,
        SendTransactionError,
    ),
)
async def update_bond_token_transfer_approval_status(
    db: DBAsyncSession,
    request: Request,
    data: UpdateTransferApprovalRequest,
    token_address: Annotated[str, Path()],
    id: Annotated[int, Path()],
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Approve or cancel a bond transfer-approval application.

    The request completes after the requested approval or cancellation succeeds.
    A successful operation makes the application and both counterparties' personal information available in transfer-approval history.

    The application must be actionable, and both counterparties must have issuer personal information registered.
    Escrow-backed approvals require completed escrow; escrow-backed applications cannot be canceled.

    Errors:
    - 400 `ContractRevertError` (code varies): the approval or cancellation contract call reverts.
    - 400 `InvalidParameterError` (code 1): the token is pending, the application state is invalid, the operation is duplicated, or cancellation is unavailable.
    - 400 `OperationNotAllowedStateError` (code 101): personal information is missing for either counterparty.
    - 401 `AuthorizationError` (code 1): authentication fails.
    - 404: the token or transfer-approval application is not present.
    - 422: the request or a header is invalid.
    - 503 `SendTransactionError` (code 2): a transaction cannot be sent.
    """

    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    _account, decrypt_password = await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Get private key
    keyfile_json = _account.keyfile
    private_key = _decode_private_key(keyfile_json, decrypt_password)

    # Get token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Get transfer approval history
    _transfer_approval: IDXTransferApproval | None = (
        await db.scalars(
            select(IDXTransferApproval)
            .where(
                and_(
                    IDXTransferApproval.id == id,
                    IDXTransferApproval.token_address == token_address,
                )
            )
            .limit(1)
        )
    ).first()
    if _transfer_approval is None:
        raise HTTPException(status_code=404, detail="transfer approval not found")

    if _transfer_approval.transfer_approved is True:
        raise InvalidParameterError("already approved")
    if _transfer_approval.cancelled is True:
        raise InvalidParameterError("canceled application")
    if (
        _transfer_approval.exchange_address != config.ZERO_ADDRESS
        and _transfer_approval.escrow_finished is not True
    ):
        raise InvalidParameterError("escrow has not been finished yet")
    if (
        data.operation_type == UpdateTransferApprovalOperationType.CANCEL
        and _transfer_approval.exchange_address != config.ZERO_ADDRESS
    ):
        # Cancellation is possible only against approval of the transfer of a token contract.
        raise InvalidParameterError("application that cannot be canceled")

    transfer_approval_op: TransferApprovalHistory | None = (
        await db.scalars(
            select(TransferApprovalHistory)
            .where(
                and_(
                    TransferApprovalHistory.token_address
                    == _transfer_approval.token_address,
                    TransferApprovalHistory.exchange_address
                    == _transfer_approval.exchange_address,
                    TransferApprovalHistory.application_id
                    == _transfer_approval.application_id,
                    TransferApprovalHistory.operation_type == data.operation_type,
                )
            )
            .limit(1)
        )
    ).first()
    if transfer_approval_op is not None:
        raise InvalidParameterError("duplicate operation")

    # Check the existence of personal information data for from_address and to_address
    _from_address_personal_info: IDXPersonalInfo | None = (
        await db.scalars(
            select(IDXPersonalInfo)
            .where(
                and_(
                    IDXPersonalInfo.account_address == _transfer_approval.from_address,
                    IDXPersonalInfo.issuer_address == issuer_address,
                )
            )
            .limit(1)
        )
    ).first()
    if _from_address_personal_info is None:
        raise OperationNotAllowedStateError(
            101, "personal information for from_address is not registered"
        )

    _to_address_personal_info: IDXPersonalInfo | None = (
        await db.scalars(
            select(IDXPersonalInfo)
            .where(
                and_(
                    IDXPersonalInfo.account_address == _transfer_approval.to_address,
                    IDXPersonalInfo.issuer_address == issuer_address,
                )
            )
            .limit(1)
        )
    ).first()
    if _to_address_personal_info is None:
        raise OperationNotAllowedStateError(
            101, "personal information for to_address is not registered"
        )

    # Send transaction
    #  - APPROVE -> approveTransfer
    #    In the case of a transfer approval for a token, if the transaction is reverted,
    #    a cancelTransfer is performed immediately.
    #  - CANCEL -> cancelTransfer
    try:
        now = str(datetime.now(UTC).replace(tzinfo=None).timestamp())
        if data.operation_type == UpdateTransferApprovalOperationType.APPROVE:
            if _transfer_approval.exchange_address == config.ZERO_ADDRESS:
                _data = {
                    "application_id": _transfer_approval.application_id,
                    "data": now,
                }
                try:
                    await IbetStraightBondContract(token_address).approve_transfer(
                        tx_params=ApproveTransferParams(**_data),  # type: ignore
                        tx_sender=issuer_address,
                        tx_sender_key=private_key,
                    )
                except ContractRevertError:
                    # If approveTransfer end with revert,
                    # cancelTransfer should be performed immediately.
                    # After cancelTransfer, ContractRevertError is returned.
                    try:
                        await IbetStraightBondContract(token_address).cancel_transfer(
                            tx_params=CancelTransferParams(**_data),  # type: ignore
                            tx_sender=issuer_address,
                            tx_sender_key=private_key,
                        )
                    except ContractRevertError:
                        raise
                    except Exception:
                        raise SendTransactionError
                    # If cancel transfer is successful, approve_transfer error is raised.
                    raise
            else:
                _data = {"escrow_id": _transfer_approval.application_id, "data": now}
                escrow = IbetSecurityTokenEscrow(_transfer_approval.exchange_address)
                try:
                    await escrow.approve_transfer(
                        tx_params=EscrowApproveTransferParams(**_data),  # type: ignore
                        tx_sender=issuer_address,
                        tx_sender_key=private_key,
                    )
                except ContractRevertError:
                    # If approveTransfer end with revert, error should be thrown immediately.
                    raise
                except Exception:
                    raise SendTransactionError
        else:  # CANCEL
            _data = {"application_id": _transfer_approval.application_id, "data": now}
            try:
                await IbetStraightBondContract(token_address).cancel_transfer(
                    tx_params=CancelTransferParams(**_data),  # type: ignore
                    tx_sender=issuer_address,
                    tx_sender_key=private_key,
                )
            except ContractRevertError:
                # If approveTransfer end with revert, error should be thrown immediately.
                raise
            except Exception:
                raise SendTransactionError
    except SendTransactionError:
        raise SendTransactionError("failed to send transaction")

    # Record operation history
    transfer_approval_op = TransferApprovalHistory()
    transfer_approval_op.token_address = _transfer_approval.token_address
    transfer_approval_op.exchange_address = _transfer_approval.exchange_address
    transfer_approval_op.application_id = _transfer_approval.application_id
    transfer_approval_op.operation_type = data.operation_type
    transfer_approval_op.from_address_personal_info = (
        _from_address_personal_info.personal_info
    )
    transfer_approval_op.to_address_personal_info = (
        _to_address_personal_info.personal_info
    )
    db.add(transfer_approval_op)
    await db.commit()


# GET: /bond/transfer_approvals/{token_address}/{id}
@router.get(
    "/transfer_approvals/{token_address}/{id}",
    operation_id="RetrieveBondTokenTransferApprovalStatus",
    response_model=TransferApprovalTokenDetailResponse,
    responses=get_routers_responses(
        InvalidParameterError,
        404,
        422,
    ),
)
async def retrieve_bond_token_transfer_approval_status(
    db: DBAsyncSession,
    token_address: Annotated[str, Path()],
    id: Annotated[int, Path()],
):
    """Retrieve one bond transfer-approval application's current derived state.

    The response reports whether the application is pending, escrow-finished, approved, or canceled.
    Available personal information from an operation or the issuer's current records is included.

    Errors:
    - 400 `InvalidParameterError` (code 1): the token is pending.
    - 404: the token or transfer-approval application is not present.
    - 422: a path parameter is invalid.
    """
    # Get token
    _token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _token is None:
        raise HTTPException(status_code=404, detail="token not found")
    if _token.token_status == TokenStatus.PENDING:
        raise InvalidParameterError("this token is temporarily unavailable")

    # Get transfer approval history
    _transfer_approval: IDXTransferApproval | None = (
        await db.scalars(
            select(IDXTransferApproval)
            .where(
                and_(
                    IDXTransferApproval.id == id,
                    IDXTransferApproval.token_address == token_address,
                )
            )
            .limit(1)
        )
    ).first()
    if _transfer_approval is None:
        raise HTTPException(status_code=404, detail="transfer approval not found")

    _transfer_approval_op: TransferApprovalHistory | None = (
        await db.scalars(
            select(TransferApprovalHistory)
            .where(
                and_(
                    TransferApprovalHistory.token_address
                    == _transfer_approval.token_address,
                    TransferApprovalHistory.exchange_address
                    == _transfer_approval.exchange_address,
                    TransferApprovalHistory.application_id
                    == _transfer_approval.application_id,
                )
            )
            .limit(1)
        )
    ).first()

    status = 0
    if (
        _transfer_approval.escrow_finished is True
        and _transfer_approval.transfer_approved is not True
        and _transfer_approval_op is None
    ):
        status = 1  # EscrowFinish(escrow_finished)
    elif (
        _transfer_approval.transfer_approved is not True
        and _transfer_approval_op is not None
        and _transfer_approval_op.operation_type
        == TransferApprovalOperationType.APPROVE.value
    ):
        status = 2  # Approve(operation completed, event synchronizing)
    elif _transfer_approval.transfer_approved is True:
        status = 2  # Approve(transferred)
    elif (
        _transfer_approval.cancelled is not True
        and _transfer_approval_op is not None
        and _transfer_approval_op.operation_type
        == TransferApprovalOperationType.CANCEL.value
    ):
        status = 3  # Cancel(operation completed, event synchronizing)
    elif _transfer_approval.cancelled is True:
        status = 3  # Cancel(canceled)

    if status == 2:
        transfer_approved = True
        cancelled = False
    elif status == 3:
        transfer_approved = False
        cancelled = True
    else:
        transfer_approved = False
        cancelled = False

    escrow_finished = False
    if _transfer_approval.exchange_address != config.ZERO_ADDRESS:
        if _transfer_approval.escrow_finished is True:
            escrow_finished = True

    if _transfer_approval.exchange_address != config.ZERO_ADDRESS:
        issuer_cancelable = False
    else:
        issuer_cancelable = True

    assert _transfer_approval.application_datetime is not None
    application_datetime_utc = pytz.timezone("UTC").localize(
        _transfer_approval.application_datetime
    )
    application_datetime = application_datetime_utc.astimezone(local_tz).isoformat()

    assert _transfer_approval.application_blocktimestamp is not None
    application_blocktimestamp_utc = pytz.timezone("UTC").localize(
        _transfer_approval.application_blocktimestamp
    )
    application_blocktimestamp = application_blocktimestamp_utc.astimezone(
        local_tz
    ).isoformat()

    if _transfer_approval.approval_datetime is not None:
        approval_datetime_utc = pytz.timezone("UTC").localize(
            _transfer_approval.approval_datetime
        )
        approval_datetime = approval_datetime_utc.astimezone(local_tz).isoformat()
    else:
        approval_datetime = None

    if _transfer_approval.approval_blocktimestamp is not None:
        approval_blocktimestamp_utc = pytz.timezone("UTC").localize(
            _transfer_approval.approval_blocktimestamp
        )
        approval_blocktimestamp = approval_blocktimestamp_utc.astimezone(
            local_tz
        ).isoformat()
    else:
        approval_blocktimestamp = None

    if _transfer_approval.cancellation_blocktimestamp is not None:
        cancellation_blocktimestamp_utc = pytz.timezone("UTC").localize(
            _transfer_approval.cancellation_blocktimestamp
        )
        cancellation_blocktimestamp = cancellation_blocktimestamp_utc.astimezone(
            local_tz
        ).isoformat()
    else:
        cancellation_blocktimestamp = None

    # Get personal information of account address
    # NOTE:
    #   If the transfer approval operation has already been performed, get the data at that time.
    #   Otherwise, get the latest data.
    if (
        _transfer_approval_op is not None
        and _transfer_approval_op.from_address_personal_info is not None
        and _transfer_approval_op.to_address_personal_info is not None
    ):
        _from_address_personal_info = _transfer_approval_op.from_address_personal_info
        _to_address_personal_info = _transfer_approval_op.to_address_personal_info
    else:
        _from_account: IDXPersonalInfo | None = (
            await db.scalars(
                select(IDXPersonalInfo)
                .where(
                    and_(
                        IDXPersonalInfo.account_address
                        == _transfer_approval.from_address,
                        IDXPersonalInfo.issuer_address == _token.issuer_address,
                    )
                )
                .limit(1)
            )
        ).first()
        _from_address_personal_info = (
            _from_account.personal_info if _from_account is not None else None
        )

        _to_account: IDXPersonalInfo | None = (
            await db.scalars(
                select(IDXPersonalInfo)
                .where(
                    and_(
                        IDXPersonalInfo.account_address
                        == _transfer_approval.to_address,
                        IDXPersonalInfo.issuer_address == _token.issuer_address,
                    )
                )
                .limit(1)
            )
        ).first()
        _to_address_personal_info = (
            _to_account.personal_info if _to_account is not None else None
        )

    history = {
        "id": _transfer_approval.id,
        "token_address": token_address,
        "exchange_address": _transfer_approval.exchange_address,
        "application_id": _transfer_approval.application_id,
        "from_address": _transfer_approval.from_address,
        "from_address_personal_information": _from_address_personal_info,
        "to_address": _transfer_approval.to_address,
        "to_address_personal_information": _to_address_personal_info,
        "amount": _transfer_approval.amount,
        "application_datetime": application_datetime,
        "application_blocktimestamp": application_blocktimestamp,
        "approval_datetime": approval_datetime,
        "approval_blocktimestamp": approval_blocktimestamp,
        "cancellation_blocktimestamp": cancellation_blocktimestamp,
        "cancelled": cancelled,
        "escrow_finished": escrow_finished,
        "transfer_approved": transfer_approved,
        "status": status,
        "issuer_cancelable": issuer_cancelable,
    }
    return json_response(history)


# POST: /bond/bulk_transfer
@router.post(
    "/bulk_transfer",
    operation_id="BulkTransferBondTokenOwnership",
    response_model=BulkTransferUploadIdResponse,
    responses=get_routers_responses(
        TokenNotExistError,
        NonTransferableTokenError,
        MultipleTokenTransferNotAllowedError,
        AuthorizationError,
        422,
    ),
)
async def bulk_transfer_bond_token_ownership(
    db: DBAsyncSession,
    request: Request,
    transfer_req: IbetStraightBondBulkTransferRequest,
    issuer_address: Annotated[str, Header()],
    eoa_password: Annotated[Optional[str], Header()] = None,
    auth_token: Annotated[Optional[str], Header()] = None,
):
    """Queue multiple forced transfers of one bond token for asynchronous processing.

    The request accepts the transfers and returns an upload identifier without waiting for them to finish.
    Poll the bulk-transfer upload and record endpoints with the returned identifier to monitor progress and outcomes.

    Every item must name the same issuer-owned bond token, which must exist and not be pending.

    Errors:
    - 400 `TokenNotExistError` (code 7): the token is absent, failed, or not issuer-owned.
    - 400 `NonTransferableTokenError` (code 8): the token is pending.
    - 400 `MultipleTokenTransferNotAllowedError` (code 9): the request contains multiple token addresses.
    - 401 `AuthorizationError` (code 1): authentication fails.
    - 422: the request or a header is invalid.
    """
    # Validate Headers
    validate_headers(
        issuer_address=(issuer_address, address_is_valid_address),
        eoa_password=(eoa_password, eoa_password_is_encrypted_value),
    )

    # Authentication
    await check_auth(
        request=request,
        db=db,
        issuer_address=issuer_address,
        eoa_password=eoa_password,
        auth_token=auth_token,
    )

    # Verify that the same token address is set.
    token_addr_set: set[str] = set()
    for _transfer in transfer_req.transfer_list:
        token_addr_set.add(_transfer.token_address)

    if len(token_addr_set) > 1:
        raise MultipleTokenTransferNotAllowedError(
            "All token_address must be the same."
        )
    token_address = token_addr_set.pop()

    # Verify that the tokens are issued by the issuer_address
    _issued_token: Token | None = (
        await db.scalars(
            select(Token)
            .options(defer(Token.abi))
            .where(
                and_(
                    Token.type == TokenType.IBET_STRAIGHT_BOND,
                    Token.issuer_address == issuer_address,
                    Token.token_address == token_address,
                    Token.token_status != TokenStatus.FAILED,
                )
            )
            .limit(1)
        )
    ).first()
    if _issued_token is None:
        raise TokenNotExistError(f"token not found: {token_address}")
    if _issued_token.token_status == TokenStatus.PENDING:
        raise NonTransferableTokenError(
            f"this token is temporarily unavailable: {token_address}"
        )

    # Generate upload_id
    upload_id = str(uuid.uuid4())

    # Add bulk transfer upload record
    _bulk_transfer_upload = BulkTransferUpload()
    _bulk_transfer_upload.upload_id = upload_id
    _bulk_transfer_upload.issuer_address = issuer_address
    _bulk_transfer_upload.token_type = TokenType.IBET_STRAIGHT_BOND
    _bulk_transfer_upload.token_address = token_address
    _bulk_transfer_upload.status = 0
    db.add(_bulk_transfer_upload)

    # add bulk transfer records
    for _transfer in transfer_req.transfer_list:
        _bulk_transfer = BulkTransfer()
        _bulk_transfer.issuer_address = issuer_address
        _bulk_transfer.upload_id = upload_id
        _bulk_transfer.token_address = _transfer.token_address
        _bulk_transfer.token_type = TokenType.IBET_STRAIGHT_BOND
        _bulk_transfer.from_address = _transfer.from_address
        _bulk_transfer.to_address = _transfer.to_address
        _bulk_transfer.amount = _transfer.amount
        _bulk_transfer.status = 0
        db.add(_bulk_transfer)

    await db.commit()

    return json_response({"upload_id": upload_id})


# GET: /bond/bulk_transfer
@router.get(
    "/bulk_transfer",
    operation_id="ListBondTokenBulkTransfers",
    response_model=BulkTransferUploadResponse,
    responses=get_routers_responses(422),
)
async def list_bond_token_bulk_transfers(
    db: DBAsyncSession,
    get_query: Annotated[ListBulkTransferUploadQuery, Query()],
    issuer_address: Annotated[Optional[str], Header()] = None,
):
    """List bond-token bulk-transfer uploads.

    Results can be filtered by issuer and token address.
    Results are paginated, with an identifier-ordered view when no issuer filter is supplied.

    Errors:
    - 422: a query parameter or optional `issuer-address` header is invalid.
    """

    # Validate Headers
    validate_headers(issuer_address=(issuer_address, address_is_valid_address))

    # Select statement
    if issuer_address is None:
        stmt = (
            select(BulkTransferUpload)
            .where(BulkTransferUpload.token_type == TokenType.IBET_STRAIGHT_BOND)
            .order_by(BulkTransferUpload.issuer_address)
        )
    else:
        stmt = select(BulkTransferUpload).where(
            and_(
                BulkTransferUpload.issuer_address == issuer_address,
                BulkTransferUpload.token_type == TokenType.IBET_STRAIGHT_BOND,
            )
        )

    if get_query.token_address is not None:
        upload_id_subquery = (
            select(distinct(BulkTransfer.upload_id).label("upload_id"))
            .where(BulkTransfer.token_address == get_query.token_address)
            .subquery()
        )
        stmt = stmt.join(
            upload_id_subquery,
            upload_id_subquery.c.upload_id == BulkTransferUpload.upload_id,
        )

    total = await db.scalar(
        stmt.with_only_columns(func.count())
        .select_from(BulkTransferUpload)
        .order_by(None)
    )
    count = total

    # Pagination
    if get_query.limit is not None:
        stmt = stmt.limit(get_query.limit)
    if get_query.offset is not None:
        stmt = stmt.offset(get_query.offset)

    # Get bulk transfer upload list
    _uploads: Sequence[BulkTransferUpload] = (await db.scalars(stmt)).all()
    uploads: list[dict[str, Any]] = []
    for _upload in _uploads:
        if _upload.created is None:
            continue
        created_utc = pytz.timezone("UTC").localize(_upload.created)
        uploads.append(
            {
                "issuer_address": _upload.issuer_address,
                "token_type": _upload.token_type,
                "token_address": _upload.token_address,
                "upload_id": _upload.upload_id,
                "status": _upload.status,
                "created": created_utc.astimezone(local_tz).isoformat(),
            }
        )

    return json_response(
        {
            "result_set": {
                "count": count,
                "offset": get_query.offset,
                "limit": get_query.limit,
                "total": total,
            },
            "bulk_transfer_uploads": uploads,
        }
    )


# GET: /bond/bulk_transfer/{upload_id}
@router.get(
    "/bulk_transfer/{upload_id}",
    operation_id="RetrieveBondTokenBulkTransfer",
    response_model=BulkTransferUploadRecordResponse,
    responses=get_routers_responses(404, 422),
)
async def retrieve_bond_token_bulk_transfer(
    db: DBAsyncSession,
    upload_id: Annotated[str, Path()],
    get_query: Annotated[ListBulkTransferQuery, Query()],
    issuer_address: Annotated[Optional[str], Header()] = None,
):
    """Retrieve item records for a bond bulk-transfer upload.

    The endpoint supports optional issuer filtering and pagination and includes available sender and recipient personal information.
    Poll this endpoint to monitor current item statuses and transaction errors.

    Errors:
    - 404: no matching bulk-transfer records exist for the upload and issuer filter.
    - 422: a query or header parameter is invalid.
    """

    # Validate Headers
    validate_headers(issuer_address=(issuer_address, address_is_valid_address))

    # Select statement
    from_address_personal_info = aliased(IDXPersonalInfo)
    to_address_personal_info = aliased(IDXPersonalInfo)
    if issuer_address is None:
        stmt = (
            select(BulkTransfer, from_address_personal_info, to_address_personal_info)
            .where(
                and_(
                    BulkTransfer.upload_id == upload_id,
                    BulkTransfer.token_type == TokenType.IBET_STRAIGHT_BOND,
                )
            )
            .outerjoin(
                from_address_personal_info,
                and_(
                    BulkTransfer.issuer_address
                    == from_address_personal_info.issuer_address,
                    BulkTransfer.from_address
                    == from_address_personal_info.account_address,
                ),
            )
            .outerjoin(
                to_address_personal_info,
                and_(
                    BulkTransfer.issuer_address
                    == to_address_personal_info.issuer_address,
                    BulkTransfer.to_address == to_address_personal_info.account_address,
                ),
            )
            .order_by(BulkTransfer.issuer_address)
        )
    else:
        stmt = (
            select(
                BulkTransfer,
                Nullable(from_address_personal_info),
                Nullable(to_address_personal_info),
            )
            .where(
                and_(
                    BulkTransfer.issuer_address == issuer_address,
                    BulkTransfer.upload_id == upload_id,
                    BulkTransfer.token_type == TokenType.IBET_STRAIGHT_BOND,
                )
            )
            .outerjoin(
                from_address_personal_info,
                and_(
                    BulkTransfer.issuer_address
                    == from_address_personal_info.issuer_address,
                    BulkTransfer.from_address
                    == from_address_personal_info.account_address,
                ),
            )
            .outerjoin(
                to_address_personal_info,
                and_(
                    BulkTransfer.issuer_address
                    == to_address_personal_info.issuer_address,
                    BulkTransfer.to_address == to_address_personal_info.account_address,
                ),
            )
        )

    total = await db.scalar(
        stmt.with_only_columns(func.count()).select_from(BulkTransfer).order_by(None)
    )
    count = total

    # Pagination
    if get_query.limit is not None:
        stmt = stmt.limit(get_query.limit)
    if get_query.offset is not None:
        stmt = stmt.offset(get_query.offset)

    # Get bulk transfer upload list
    _bulk_transfers: Sequence[
        tuple[BulkTransfer, IDXPersonalInfo | None, IDXPersonalInfo | None]
    ] = (await db.execute(stmt)).tuples().all()
    bulk_transfers: list[dict[str, Any]] = []
    for (
        _bulk_transfer,
        _from_address_personal_info,
        _to_address_personal_info,
    ) in _bulk_transfers:
        bulk_transfers.append(
            {
                "issuer_address": _bulk_transfer.issuer_address,
                "token_type": _bulk_transfer.token_type,
                "upload_id": _bulk_transfer.upload_id,
                "token_address": _bulk_transfer.token_address,
                "from_address": _bulk_transfer.from_address,
                "from_address_personal_information": (
                    _from_address_personal_info.personal_info
                    if _from_address_personal_info is not None
                    else None
                ),
                "to_address": _bulk_transfer.to_address,
                "to_address_personal_information": (
                    _to_address_personal_info.personal_info
                    if _to_address_personal_info is not None
                    else None
                ),
                "amount": _bulk_transfer.amount,
                "status": _bulk_transfer.status,
                "transaction_error_code": _bulk_transfer.transaction_error_code,
                "transaction_error_message": _bulk_transfer.transaction_error_message,
            }
        )

    if len(bulk_transfers) < 1:
        raise HTTPException(status_code=404, detail="bulk transfer not found")

    return json_response(
        {
            "result_set": {
                "count": count,
                "offset": get_query.offset,
                "limit": get_query.limit,
                "total": total,
            },
            "bulk_transfer_upload_records": bulk_transfers,
        }
    )
