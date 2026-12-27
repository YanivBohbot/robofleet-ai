import { HttpException, type HttpStatus } from '@nestjs/common';

/**
 * An expected 5xx whose message was written for the caller. ProblemDetailsFilter shows it as
 * `detail`; it hides the message of every other 5xx. Never put an internal error message in it.
 */
export class ExplainedHttpException extends HttpException {
  constructor(status: HttpStatus, detail: string) {
    super(detail, status);
  }
}
