import { Transform } from 'class-transformer';
import { IsEmail, IsString, Length, MaxLength } from 'class-validator';

/** POST /api/v1/auth/login body (openapi `login`). Unknown fields are rejected by the global pipe. */
export class LoginDto {
  @Transform(({ value }: { value: unknown }) => (typeof value === 'string' ? value.trim() : value))
  @IsEmail()
  @MaxLength(254)
  email!: string;

  /** Bounded before any hashing: a multi-megabyte "password" must not reach argon2 (DoS guard). */
  @IsString()
  @Length(8, 256)
  password!: string;
}

/** 200 body (openapi `login`). Field names follow the API's snake_case. */
export interface LoginResponse {
  access_token: string;
  token_type: 'Bearer';
  expires_in_s: number;
  role: string;
}
