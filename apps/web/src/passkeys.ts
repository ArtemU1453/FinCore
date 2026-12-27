export type RegistrationOptionsResponse = {
  challenge_id: string;
  options: PublicKeyCredentialCreationOptionsJSON;
};

export type AuthenticationOptionsResponse = {
  challenge_id: string;
  options: PublicKeyCredentialRequestOptionsJSON;
};

type PublicKeyCredentialDescriptorJSON = {
  id: string;
  type: "public-key";
  transports?: AuthenticatorTransport[];
};

export type PublicKeyCredentialCreationOptionsJSON = Omit<
  PublicKeyCredentialCreationOptions,
  "challenge" | "user" | "excludeCredentials"
> & {
  challenge: string;
  user: Omit<PublicKeyCredentialUserEntity, "id"> & { id: string };
  excludeCredentials?: PublicKeyCredentialDescriptorJSON[];
};

export type PublicKeyCredentialRequestOptionsJSON = Omit<
  PublicKeyCredentialRequestOptions,
  "challenge" | "allowCredentials"
> & {
  challenge: string;
  allowCredentials?: PublicKeyCredentialDescriptorJSON[];
};

function decodeBase64Url(value: string): ArrayBuffer {
  const normalized = value.replace(/-/g, "+").replace(/_/g, "/");
  const binary = atob(normalized.padEnd(Math.ceil(normalized.length / 4) * 4, "="));
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  return bytes.buffer;
}

function encodeBase64Url(value: ArrayBuffer): string {
  const bytes = new Uint8Array(value);
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

function serializeDescriptor(
  descriptor: PublicKeyCredentialDescriptorJSON,
): PublicKeyCredentialDescriptor {
  return {
    ...descriptor,
    id: decodeBase64Url(descriptor.id),
  };
}

function serializeCreationOptions(
  options: PublicKeyCredentialCreationOptionsJSON,
): PublicKeyCredentialCreationOptions {
  return {
    ...options,
    challenge: decodeBase64Url(options.challenge),
    user: {
      ...options.user,
      id: decodeBase64Url(options.user.id),
    },
    excludeCredentials: options.excludeCredentials?.map(serializeDescriptor),
  };
}

function serializeRequestOptions(
  options: PublicKeyCredentialRequestOptionsJSON,
): PublicKeyCredentialRequestOptions {
  return {
    ...options,
    challenge: decodeBase64Url(options.challenge),
    allowCredentials: options.allowCredentials?.map(serializeDescriptor),
  };
}

function serializeCredentialBase(credential: PublicKeyCredential) {
  return {
    id: credential.id,
    rawId: encodeBase64Url(credential.rawId),
    type: credential.type,
    authenticatorAttachment: credential.authenticatorAttachment,
    clientExtensionResults: credential.getClientExtensionResults(),
  };
}

export function supportsPasskeys(): boolean {
  return (
    typeof window !== "undefined" &&
    window.isSecureContext &&
    "PublicKeyCredential" in window &&
    typeof navigator.credentials?.create === "function" &&
    typeof navigator.credentials?.get === "function"
  );
}

export async function registerPasskey(
  fetchOptions: () => Promise<RegistrationOptionsResponse>,
  verify: (payload: {
    challenge_id: string;
    name: string;
    credential: Record<string, unknown>;
  }) => Promise<unknown>,
): Promise<void> {
  const { challenge_id, options } = await fetchOptions();
  const credential = await navigator.credentials.create({
    publicKey: serializeCreationOptions(options),
  });

  if (!(credential instanceof PublicKeyCredential)) {
    throw new Error("Устройство не вернуло Passkey.");
  }

  const response = credential.response as AuthenticatorAttestationResponse;
  await verify({
    challenge_id,
    name: "iPhone / устройство",
    credential: {
      ...serializeCredentialBase(credential),
      response: {
        clientDataJSON: encodeBase64Url(response.clientDataJSON),
        attestationObject: encodeBase64Url(response.attestationObject),
        transports: response.getTransports?.() ?? [],
      },
    },
  });
}

export async function authenticateWithPasskey(
  fetchOptions: () => Promise<AuthenticationOptionsResponse>,
  verify: (payload: {
    challenge_id: string;
    credential: Record<string, unknown>;
  }) => Promise<unknown>,
): Promise<void> {
  const { challenge_id, options } = await fetchOptions();
  const credential = await navigator.credentials.get({
    publicKey: serializeRequestOptions(options),
  });

  if (!(credential instanceof PublicKeyCredential)) {
    throw new Error("Passkey не был получен от устройства.");
  }

  const response = credential.response as AuthenticatorAssertionResponse;
  await verify({
    challenge_id,
    credential: {
      ...serializeCredentialBase(credential),
      response: {
        clientDataJSON: encodeBase64Url(response.clientDataJSON),
        authenticatorData: encodeBase64Url(response.authenticatorData),
        signature: encodeBase64Url(response.signature),
        userHandle: response.userHandle ? encodeBase64Url(response.userHandle) : null,
      },
    },
  });
}
