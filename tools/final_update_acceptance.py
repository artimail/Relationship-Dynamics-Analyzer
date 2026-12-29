"""Offline synthetic acceptance with bounded diagnostics, never exception text/data."""
from pathlib import Path
import re
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
TESTS=('tests.test_result_reset','tests.test_forwarded','tests.test_hotfix112',
       'tests.test_web.WebTests.test_reset_api_csrf_confirmation_selective_resume')

def safe_name(value):
    return value if re.fullmatch(r'[A-Za-z0-9_.<>]+',value or '') and len(value)<300 else 'redacted'

def failure_info(test,err,outcome):
    kind,error,tb=err
    frames=[]
    while tb:
        code=tb.tb_frame.f_code
        try:
            relative=Path(code.co_filename).resolve().relative_to(ROOT).as_posix()
            file=relative if re.fullmatch(r'[A-Za-z0-9_./-]+',relative) else '<runtime>'
        except (ValueError,OSError):file='<runtime>'
        frames.append({'file':file,'function':safe_name(code.co_name),'line':tb.tb_lineno})
        tb=tb.tb_next
    value={'test':safe_name(test.id()),'outcome':outcome,
           'exception_type':safe_name(kind.__module__+'.'+kind.__name__), 'frames':frames[-12:]}
    for name in ('errno','winerror','hresult'):
        number=getattr(error,name,None)
        if type(number) is int:value[name]=number
    return value

def verify(on_progress=None,*,suite=None):
    suite=unittest.defaultTestLoader.loadTestsFromNames(TESTS) if suite is None else suite
    total=suite.countTestCases()
    state={'passed':False,'stage':'synthetic_regressions','tests':0,'total':total,
           'synthetic_only':True,'real_database_opened':False,'llm_calls':0,
           'network_policy':'forbidden','failures':[],'skipped':0,'current_test':None}
    def publish():
        if on_progress:on_progress(dict(state,failures=list(state['failures'])))
    class Result(unittest.TestResult):
        def startTest(self,test):
            super().startTest(test)
            state['current_test']=safe_name(test.id());publish()
        def stopTest(self,test):
            super().stopTest(test)
            state['tests']=self.testsRun;publish()
        def record(self,test,err,outcome):
            if len(state['failures'])<64:state['failures'].append(failure_info(test,err,outcome))
            publish()
        def addError(self,test,err):
            self.errors.append((test,'redacted'));self.record(test,err,'error')
        def addFailure(self,test,err):
            self.failures.append((test,'redacted'));self.record(test,err,'failure')
        def addSubTest(self,test,subtest,err):
            if err:
                if issubclass(err[0],test.failureException):self.addFailure(test,err)
                else:self.addError(test,err)
        def addSkip(self,test,reason):
            self.skipped.append((test,'redacted'));state['skipped']=len(self.skipped);publish()
        def addUnexpectedSuccess(self,test):
            super().addUnexpectedSuccess(test)
            state['failures'].append({'test':safe_name(test.id()),'outcome':'unexpected_success'})
    publish()
    result=Result()
    # Deny I/O rather than fabricate successful responses for unmocked dependencies.
    with patch('urllib.request.OpenerDirector.open',side_effect=ValueError('synthetic_acceptance_network_forbidden')):
        suite.run(result)
    state.update(passed=bool(total) and result.wasSuccessful() and not result.skipped and not result.expectedFailures and result.testsRun==total,
                 tests=result.testsRun,current_test=None,stage='complete')
    publish()
    if not state['passed']:raise ValueError('final_synthetic_regressions_failed')
    return state
