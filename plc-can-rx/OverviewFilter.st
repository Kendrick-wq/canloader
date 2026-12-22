(* Build sorted 29-bit ranges. The standard telemetry stream is UPD 0C,
   destination FF. Three bands per cluster fit in the module's 30 slots.
   The selected detail cluster uses six complete source ranges for AUP,
   UPD and ARQ, including both values of bit 24. *)
FilterRangeSlot := 0;
FOR FilterIndex := 6 TO 19 DO
    IF (FilterIndex = 12) OR ((FilterCluster <> UDINT#0) AND
        ((FilterIndex <= 7) OR (FilterIndex = 13) OR (FilterIndex >= 18))) THEN
        FOR FilterSource := 80 TO 88 DO
            FilterBase := TO_UDINT(FilterIndex) * UDINT#16777216
                        + TO_UDINT(FilterSource) * UDINT#65536;
            IF TO_UDINT(FilterSource) = FilterCluster THEN
                FilterRanges[FilterRangeSlot].udiFrom := FilterBase;
                FilterRanges[FilterRangeSlot].udiTo := FilterBase + UDINT#65535;
                FilterRangeSlot := FilterRangeSlot + 1;
            ELSIF FilterIndex = 12 THEN
                FilterBase := FilterBase + UDINT#16#FF00;
                FilterRanges[FilterRangeSlot].udiFrom := FilterBase + UDINT#50;
                FilterRanges[FilterRangeSlot].udiTo := FilterBase + UDINT#53;
                FilterRanges[FilterRangeSlot + 1].udiFrom := FilterBase + UDINT#80;
                FilterRanges[FilterRangeSlot + 1].udiTo := FilterBase + UDINT#93;
                FilterRanges[FilterRangeSlot + 2].udiFrom := FilterBase + UDINT#245;
                FilterRanges[FilterRangeSlot + 2].udiTo := FilterBase + UDINT#246;
                FilterRangeSlot := FilterRangeSlot + 3;
            END_IF;
        END_FOR;
    END_IF;
END_FOR;
FOR FilterIndex := FilterRangeSlot TO 29 DO
    FilterRanges[FilterIndex].udiFrom := UDINT#0;
    FilterRanges[FilterIndex].udiTo := UDINT#0;
END_FOR;
