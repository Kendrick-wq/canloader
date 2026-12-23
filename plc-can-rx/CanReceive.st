(* Validate and copy the full request before making any frame eligible to send. *)
CanBatchTimer(IN := CanBatchBusy AND NOT CanBatchProgress, PT := T#2s);
CanBatchProgress := FALSE;
IF CanBatchResultSequence = UDINT#4294967295 THEN
    CanBatchExpected := UDINT#1;
ELSE
    CanBatchExpected := CanBatchResultSequence + UDINT#1;
END_IF;

IF NOT CanBatchBusy AND (CanBatchSubmitSequence = CanBatchExpected) THEN
    CanBatchAcceptedSequence := CanBatchExpected;
    CanBatchHandoffCount := 0;
    IF NOT CanBatchReady THEN
        CanBatchResult := USINT#3;
        CanBatchResultSequence := CanBatchExpected;
    ELSE
        CanBatchLength := CanBatchCount;
        CanBatchValid := (CanBatchLength >= 1) AND (CanBatchLength <= 208);
        IF CanBatchValid THEN
            CanBatchRequest := CanBatchPayload;
            FOR CanBatchIndex := 0 TO CanBatchLength - 1 DO
                CanBatchOffset := CanBatchIndex * 4;
                CanBatchWord := CanBatchRequest[CanBatchOffset];
                CanBatchFrames[CanBatchIndex].diID :=
                    TO_DINT(CanBatchWord AND DWORD#16#1FFFFFFF);
                CanBatchFrames[CanBatchIndex].xFrameFormat :=
                    (CanBatchWord AND DWORD#16#20000000) <> DWORD#0;
                CanBatchFrames[CanBatchIndex].xFrameType :=
                    (CanBatchWord AND DWORD#16#40000000) <> DWORD#0;
                IF ((CanBatchWord AND DWORD#16#80000000) <> DWORD#0)
                    OR (CanBatchRequest[CanBatchOffset + 1] > DWORD#8)
                    OR (NOT CanBatchFrames[CanBatchIndex].xFrameFormat
                        AND (CanBatchFrames[CanBatchIndex].diID > DINT#2047)) THEN
                    CanBatchValid := FALSE;
                    EXIT;
                END_IF;
                CanBatchFrames[CanBatchIndex].iDLC :=
                    TO_INT(CanBatchRequest[CanBatchOffset + 1]);
                FOR CanByte := 1 TO 8 DO
                    CanBatchFrames[CanBatchIndex].arrData[CanByte] := BYTE#0;
                    IF NOT CanBatchFrames[CanBatchIndex].xFrameType
                        AND (CanByte <= CanBatchFrames[CanBatchIndex].iDLC) THEN
                        CanBatchWord := CanBatchRequest[CanBatchOffset + 2 + ((CanByte - 1) / 4)];
                        CanBatchFrames[CanBatchIndex].arrData[CanByte] := DWORD_TO_BYTE(
                            SHR(CanBatchWord, ((CanByte - 1) MOD 4) * 8) AND DWORD#16#FF);
                    END_IF;
                END_FOR;
                CanBatchFrames[CanBatchIndex].udiSequence := UDINT#0;
                CanBatchFrames[CanBatchIndex].xUsed := TRUE;
            END_FOR;
        END_IF;
        IF CanBatchValid THEN
            CanBatchBusy := TRUE;
            CanBatchResult := USINT#0;
            CanBatchWaveSize := 0;
        ELSE
            CanBatchResult := USINT#2;
            CanBatchResultSequence := CanBatchExpected;
        END_IF;
    END_IF;
END_IF;

(* The library drains the send array in slot order. Limit each wave to 32
   and wait for its handoff count before reusing the same slots. *)
IF CanBatchBusy AND (CanBatchWaveSize = 0) AND NOT CanBatchTimer.Q
    AND CanRxReady AND (CanTxModulePending <= USINT#32) THEN
    CanBatchWaveSize := MIN(32, CanBatchLength - CanBatchHandoffCount);
    CanBatchWaveDone := 0;
    CanBatchCounter := CanComm.udiMessagesSend;
    FOR CanSlot := 1 TO CanBatchWaveSize DO
        CanData.arrMessagesSend[CanSlot] :=
            CanBatchFrames[CanBatchHandoffCount + CanSlot - 1];
    END_FOR;
END_IF;

(* One request may be outstanding. The host writes CanTxFrame first, then
   commits with the next sequence and holds both until CanTxResultSequence. *)
CanTxTimer(IN := CanTxAcceptedSequence <> CanTxResultSequence, PT := T#1s);
IF CanTxResultSequence = UDINT#4294967295 THEN
    CanTxExpectedSequence := UDINT#1;
ELSE
    CanTxExpectedSequence := CanTxResultSequence + UDINT#1;
END_IF;

IF (CanTxAcceptedSequence = CanTxResultSequence)
    AND (CanTxSubmitSequence = CanTxExpectedSequence) THEN
    CanTxRequest := CanTxFrame;
    IF CanBatchBusy OR CanTxFault OR NOT CanRxReady THEN
        CanTxResult := USINT#3;
        CanTxAcceptedSequence := CanTxExpectedSequence;
        CanTxResultSequence := CanTxExpectedSequence;
    ELSIF (CanTxRequest.iDLC < 0) OR (CanTxRequest.iDLC > 8)
        OR (CanTxRequest.diID < DINT#0)
        OR (CanTxRequest.diID > DINT#536870911)
        OR (NOT CanTxRequest.xFrameFormat AND (CanTxRequest.diID > DINT#2047)) THEN
        CanTxResult := USINT#2;
        CanTxAcceptedSequence := CanTxExpectedSequence;
        CanTxResultSequence := CanTxExpectedSequence;
    ELSIF CanTxReady THEN
        FOR CanByte := 1 TO 8 DO
            IF CanTxRequest.xFrameType OR (CanByte > CanTxRequest.iDLC) THEN
                CanTxRequest.arrData[CanByte] := BYTE#0;
            END_IF;
        END_FOR;
        CanTxRequest.udiSequence := UDINT#0;
        CanTxRequest.xUsed := TRUE;
        CanTxCounterBefore := CanComm.udiMessagesSend;
        CanData.arrMessagesSend[0] := CanTxRequest;
        CanTxAcceptedSequence := CanTxExpectedSequence;
    END_IF;
END_IF;

(* Each program instance reinitializes only its own CAN block. Failed
   transaction results and sequence numbers remain available to the host. *)
CanRecoveryOffTimer(IN := CanRecoveryState = USINT#1, PT := T#2s);
CanRecoveryOnTimer(IN := CanRecoveryState = USINT#2, PT := T#2s);
CASE CanRecoveryState OF
    0:
        IF CanTxFault OR (CanRxDiag = WORD#16#C414) THEN
            CanRecoveryDiag := CanRxDiag;
            CanTxFault := TRUE;
            CanRecoveryState := USINT#1;
        END_IF;
    1:
        IF NOT CanComm.xActive THEN
            CanRecoveryState := USINT#2;
        END_IF;
    2:
        IF CanComm.xActive AND NOT CanComm.xError
            AND NOT CanComm.xCC_BusOff AND (CanComm.wDiagCode = WORD#16#8000) THEN
            CanTxFault := FALSE;
            CanRecoveryState := USINT#0;
        END_IF;
END_CASE;
IF ((CanRecoveryState = USINT#1) AND CanRecoveryOffTimer.Q)
    OR ((CanRecoveryState = USINT#2) AND CanRecoveryOnTimer.Q) THEN
    CanRecoveryState := USINT#3;
END_IF;
CanRecoveryBackoff(IN := CanRecoveryState = USINT#3, PT := T#3s);
IF CanRecoveryBackoff.Q THEN
    CanRecoveryState := USINT#1;
END_IF;

(* Receive mode 2 reserves a slot for every frame, including repeated IDs. *)
CanInputCopy := CanInputPD;
CanComm(
    xActivate := (CanRecoveryState = USINT#0) OR (CanRecoveryState = USINT#2),
    xReceive := CanComm.xActive AND (CanRecoveryState = USINT#0),
    xReceiveMode := FALSE,
    xSend := CanComm.xActive AND NOT CanTxFault,
    tBusTimeout := T#500ms,
    arrInputPD := CanInputCopy,
    arrOutputPD := CanOutputPD,
    udtCanData := CanData
);

CanRxReady := (CanRecoveryState = USINT#0) AND CanComm.xActive AND NOT CanComm.xError
              AND (CanComm.wDiagCode = WORD#16#8000)
              AND NOT CanComm.xCC_BusOff;
CanRxDiag := CanComm.wDiagCode;
IF (CanRecoveryState <> USINT#0) AND (CanRecoveryDiag <> WORD#16#0000) THEN
    CanRxDiag := CanRecoveryDiag;
END_IF;
CanRxAddDiag := CanComm.wAddDiagCode;
CanRxBusOff := CanComm.xCC_BusOff;
IF CanComm.xCAIN_OVR AND NOT CanFifoPrev THEN
    CanFifoOverruns := CanFifoOverruns + UDINT#1;
END_IF;
IF CanComm.xCC_OVR AND NOT CanControllerPrev THEN
    CanControllerOverruns := CanControllerOverruns + UDINT#1;
END_IF;
CanFifoPrev := CanComm.xCAIN_OVR;
CanControllerPrev := CanComm.xCC_OVR;
CanRxOverrunNow := CanComm.xCAIN_OVR OR CanComm.xCC_OVR
                   OR (CanComm.wDiagCode = WORD#16#C420);
IF CanRxOverrunNow AND NOT CanRxOverrunPrevious THEN
    CanRxOverrunEvents := CanRxOverrunEvents + UDINT#1;
END_IF;
CanRxOverrunPrevious := CanRxOverrunNow;
CanRxOverrun := CanRxOverrun OR CanRxOverrunNow;
CanRxModulePending := CanComm.usiReceiveBufferCount;
(* Byte 3 high nibble changes when the module presents the next input box.
   Count boxes independently from the operator's history selection. *)
IF CanRxReady AND (CanInputCopy[2] > BYTE#0) THEN
    IF NOT CanRxBoxValid OR (CanRxBoxId <> (CanInputCopy[3] AND BYTE#16#F0)) THEN
        CanRxBoxes := CanRxBoxes + UDINT#1;
        CanRxBoxId := CanInputCopy[3] AND BYTE#16#F0;
        CanRxBoxValid := TRUE;
    END_IF;
ELSIF NOT CanRxReady THEN
    CanRxBoxValid := FALSE;
END_IF;
IF CanRxModulePending > CanRxModuleHighWater THEN
    CanRxModuleHighWater := CanRxModulePending;
END_IF;
CanRxTxCount := CanComm.udiMessagesSend;
CanTxModulePending := CanComm.usiSendBufferCount;

IF CanTxAcceptedSequence <> CanTxResultSequence THEN
    IF CanComm.udiMessagesSend <> CanTxCounterBefore THEN
        (* The function block confirms transfer to the module's TX FIFO. *)
        CanTxResult := USINT#1;
        CanTxResultSequence := CanTxAcceptedSequence;
    ELSIF NOT CanComm.xActive OR CanComm.xCC_BusOff
        OR (CanComm.wDiagCode = WORD#16#C414) OR CanTxTimer.Q THEN
        (* Delivery is uncertain. Block further TX and never replay this slot. *)
        CanData.arrMessagesSend[0].xUsed := FALSE;
        CanTxFault := TRUE;
        CanTxResult := USINT#4;
        CanTxResultSequence := CanTxAcceptedSequence;
    END_IF;
END_IF;

IF CanBatchBusy THEN
    IF CanBatchWaveSize > 0 THEN
        IF CanRxTxCount >= CanBatchCounter THEN
            CanBatchDelta := CanRxTxCount - CanBatchCounter;
        ELSE
            CanBatchDelta := (UDINT#4294967295 - CanBatchCounter) + CanRxTxCount + UDINT#1;
        END_IF;
        CanBatchCounter := CanRxTxCount;
        IF CanBatchDelta > INT_TO_UDINT(CanBatchWaveSize - CanBatchWaveDone) THEN
            (* An unexpected sender or counter reset makes attribution unsafe. *)
            CanTxFault := TRUE;
        ELSIF CanBatchDelta > UDINT#0 THEN
            CanBatchWaveDone := CanBatchWaveDone + UDINT_TO_INT(CanBatchDelta);
            CanBatchHandoffCount := CanBatchHandoffCount + UDINT_TO_INT(CanBatchDelta);
            CanBatchProgress := TRUE;
            IF CanBatchWaveDone = CanBatchWaveSize THEN
                CanBatchWaveSize := 0;
            END_IF;
        END_IF;
    END_IF;
    IF CanTxFault OR NOT CanComm.xActive OR CanRxBusOff
        OR (CanRxDiag = WORD#16#C414) OR CanBatchTimer.Q THEN
        FOR CanSlot := 1 TO 32 DO
            CanData.arrMessagesSend[CanSlot].xUsed := FALSE;
        END_FOR;
        CanTxFault := TRUE;
        CanBatchResult := USINT#4;
        CanBatchResultSequence := CanBatchAcceptedSequence;
        CanBatchBusy := FALSE;
    ELSIF CanBatchHandoffCount = CanBatchLength THEN
        CanBatchResult := USINT#1;
        CanBatchResultSequence := CanBatchAcceptedSequence;
        CanBatchBusy := FALSE;
    END_IF;
END_IF;

CanTxReady := CanRxReady AND NOT CanTxFault AND NOT CanTxTimer.Q
              AND NOT CanBatchBusy
              AND (CanTxAcceptedSequence = CanTxResultSequence)
              AND NOT CanData.arrMessagesSend[0].xUsed
              AND (CanTxModulePending < USINT#60);

CanBatchSlotsFree := TRUE;
IF CanTxReady THEN
    (* Only slots 1..32 are owned by the batch sender. *)
    FOR CanSlot := 1 TO 32 DO
        IF CanData.arrMessagesSend[CanSlot].xUsed THEN
            CanBatchSlotsFree := FALSE;
            EXIT;
        END_IF;
    END_FOR;
END_IF;
CanBatchReady := CanTxReady AND CanBatchSlotsFree;

FOR CanSlot := 0 TO 199 DO
    (* Always drain inactive stations. Never leave a full FB array on a switch. *)
    IF CanRxHistoryMuted AND CanData.arrMessagesReceive[CanSlot].xUsed THEN
        CanData.arrMessagesReceive[CanSlot].xUsed := FALSE;
    ELSIF CanData.arrMessagesReceive[CanSlot].xUsed THEN
        CanRxFrame := CanData.arrMessagesReceive[CanSlot];
        CanData.arrMessagesReceive[CanSlot].xUsed := FALSE;

        IF (CanRxFrame.iDLC >= 0) AND (CanRxFrame.iDLC <= 8) THEN
            FOR CanByte := 1 TO 8 DO
                IF CanRxFrame.xFrameType OR (CanByte > CanRxFrame.iDLC) THEN
                    CanRxFrame.arrData[CanByte] := BYTE#0;
                END_IF;
            END_FOR;

            IF CanRxCount = UDINT#4294967295 THEN
                CanRxFrame.udiSequence := UDINT#1;
            ELSE
                CanRxFrame.udiSequence := CanRxCount + UDINT#1;
            END_IF;

            CanRxHistory[CanRxNext] := CanRxFrame;
            CanRxLast := CanRxFrame;
            CanRxLastIndex := CanRxNext;
            IF CanRxNext = 199 THEN
                CanRxNext := 0;
            ELSE
                CanRxNext := CanRxNext + 1;
            END_IF;
            CanRxCount := CanRxFrame.udiSequence;
        ELSE
            CanRxInvalid := TRUE;
        END_IF;
    END_IF;
END_FOR;
