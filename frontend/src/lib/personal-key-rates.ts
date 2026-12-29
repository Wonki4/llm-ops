// Who counts TPM and RPM of personal keys: LiteLLM as well, or the gateway alone.

/** A key with other values in LiteLLM than the portal gives. Somebody set them, so they stay. */
export interface OtherKey {
  user_id: string;
  name: string | null;
  key_alias: string | null;
  tpm: number | null;
  rpm: number | null;
}

export interface PersonalKeyRates {
  only_gateway: boolean;
  /** What LiteLLM gets with every new key as long as it counts too. */
  tpm: number;
  rpm: number;
  /** Keys that have just that in LiteLLM, and keys with something else. */
  same: number;
  other: number;
  /** Keys without values in LiteLLM that would get them again. */
  emptied: number;
  items: OtherKey[];
  /** What holds everybody in the gateway. */
  default: { tpm: number | null; rpm: number | null };
}

/** What can be done now. `missing` says that it needs TPM and RPM for everybody first. */
export function stepsOf({ only_gateway, same, emptied, default: rate }: PersonalKeyRates) {
  const fill = only_gateway || emptied > 0;
  const missing = !fill && (rate.tpm === null || rate.rpm === null);
  return { empty: only_gateway ? same > 0 : !fill && !missing, fill, missing };
}
