#!/usr/bin/python
#################################################################
# Use and redistribution is source and binary forms is permitted
# subject to the OMG-DDS INTEROPERABILITY TESTING LICENSE found
# at the following URL:
#
# https://github.com/omg-dds/dds-xtypes/blob/master/LICENSE.md
#
#################################################################

import importlib
import os
import time
import re
import pexpect
import argparse
import junitparser
import multiprocessing
from datetime import datetime
import tempfile
from os.path import exists
import inspect
import platform

if __name__ == "__main__" and platform.system() == "Darwin":
    multiprocessing.set_start_method('fork')

import print_ids
from interoperability_test_utilities import ReturnCode, log_message, no_check, \
        remove_ansi_colors, check_pub_sub_app_params

# This parameter is used to save the samples the Publisher sends.
# MAX_SAMPLES_SAVED is the maximum number of samples saved.
MAX_SAMPLES_SAVED = 500

def run_subscriber_test(
        name_executable: str,
        parameters: str,
        produced_code: "list[int]",
        produced_code_index: int,
        subscriber_index: int,
        samples_sent: "list[multiprocessing.Queue]",
        last_sample_saved: "list[multiprocessing.Queue]",
        verbosity: bool,
        timeout: int,
        file: tempfile.TemporaryFile,
        subscriber_finished: multiprocessing.Event,
        publishers_finished: "list[multiprocessing.Event]",
        check_function: "function"):

    """ This function runs the subscriber test application with
        the specified parameters. Then it saves the
        return code in the variable produced_code.

        name_executable <<in>>: name of the test application to run
                as a Subscriber.
        parameters <<in>>: test application parameter list.
        produced_code <<out>>: this variable will be overwritten with
                the obtained ReturnCode.
        produced_code_index <<in>>: index of the produced_code list
                where the ReturnCode is saved.
        subscriber_index <<in>>: index of the subscriber. For the first
                subscriber it is 1, for the second 2, etc.
        samples_sent <<in>>: list of multiprocessing Queues with the samples
                the Publishers send. Element 1 of the list is for
                Publisher 1, etc.
        last_sample_saved <<in>>: list of multiprocessing Queues with the last
                sample saved on samples_sent for each Publisher. Element 1 of
                the list is for Publisher 1, etc.
        verbosity <<in>>: print debug information.
        timeout <<in>>: time pexpect waits until it matches a pattern.
        file <<inout>>: temporal file to save test application output.
        subscriber_finished <<inout>>: object event from multiprocessing
                that is set when the subscriber is finished.
        publishers_finished <<inout>>: list of events from multiprocessing
                that are set when the publishers are finished.
                Element 1 of the list is for Publisher 1, etc.
        check_function <<in>>: function to check how the samples are received
                by the Subscriber. By default it does not check anything.

        The function runs the test application as a Subscriber
        with the parameters defined.
        The Subscriber test application follows the next steps:
            * The topic is created.
            * The Data Reader is created.
            * The Data Reader matches with a Data Writer.
            * The Data Reader detects the Data Writer as alive.
            * The Data Reader receives data.

        If the test application passes one step, it prints a specific
        string pattern. This function matches that pattern and and waits
        for the next input string from the test application. If the
        test application stops at some step, it prints an error message.
        When this function matches an error string (or doesn't match
        an expected pattern in the specified timeout),
        the corresponding ReturnCode is saved in
        produced_code[produced_code_index] and the process finishes.
    """
    try:
        # Step 1: run the executable
        log_message(f'Running test application Subscriber {subscriber_index}',
                verbosity)
        child_sub = pexpect.spawnu(f'{name_executable} {parameters}')
        child_sub.logfile = file

        # Step 2: Check if the topic is created
        log_message(f'Subscriber {subscriber_index}: Waiting for topic creation',
                verbosity)
        index = child_sub.expect(
            [
                'Create topic:', # index = 0
                pexpect.TIMEOUT, # index = 1
                pexpect.EOF # index = 2
            ],
            timeout
        )

        if index == 1 or index == 2:
            produced_code[produced_code_index] = ReturnCode.TOPIC_NOT_CREATED
        elif index == 0:
            # Step 3: Check if the reader is created
            log_message(f'Subscriber {subscriber_index}: Waiting for DataReader '
                    'creation', verbosity)
            index = child_sub.expect(
                [
                    'Create reader for topic:', # index = 0
                    'failed to create content filtered topic', # index = 1
                    pexpect.TIMEOUT, # index = 2
                    pexpect.EOF # index = 2
                ],
                timeout
            )

            if index == 2 or index == 3:
                produced_code[produced_code_index] = ReturnCode.READER_NOT_CREATED
            elif index == 1:
                produced_code[produced_code_index] = ReturnCode.FILTER_NOT_CREATED
            elif index == 0:
                # Step 4: Check if the reader matches the writer
                log_message(f'Subscriber {subscriber_index}: Waiting for matching '
                        'DataWriter', verbosity)
                # the normal flow of the application is to find on_subscription_matched()
                # and then on_liveliness_changed(). However, in some cases the
                # situation is the opposite. This will handle those cases.
                # pexpect searches the results in order, so a matching on
                # on_subscription_matched() takes precedence over on_liveliness_changed()
                index = child_sub.expect(
                    [
                        r'\[[0-9]+\]', # index = 0
                        'on_requested_incompatible_qos()', # index = 1
                        'on_requested_deadline_missed()', # index = 2
                        'sample_received()', # index = 3
                        'on_inconsistent_topic', # index = 4
                        pexpect.TIMEOUT, # index = 5
                        pexpect.EOF, # index = 6
                    ],
                    timeout
                )

                if index == 1:
                    produced_code[produced_code_index] = ReturnCode.INCOMPATIBLE_QOS
                elif index == 2:
                    produced_code[produced_code_index] = ReturnCode.DEADLINE_MISSED
                elif index == 4:
                    produced_code[produced_code_index] = ReturnCode.INCONSISTENT_TOPIC
                elif index == 5 or index == 6:
                    produced_code[produced_code_index] = ReturnCode.DATA_NOT_RECEIVED
                elif index == 0 or index == 3:
                    # Step 5: Receiving samples
                    log_message(f'Subscriber {subscriber_index}: Receiving samples',
                        verbosity)

                    # this is used to check how the samples are arriving
                    # to the Subscriber. By default it does not check
                    # anything and returns ReturnCode.OK.
                    produced_code[produced_code_index] = check_function(
                        child_sub, samples_sent, last_sample_saved, timeout)

        subscriber_finished.set()   # set subscriber as finished
        log_message(f'Subscriber {subscriber_index}: Waiting for Publishers to '
                'finish', verbosity)
        for element in publishers_finished:
            element.wait()   # wait for all publishers to finish
        # Send SIGINT to nicely close the application
        child_sub.sendintr()
    except OSError as e:
        produced_code[produced_code_index] = ReturnCode.READER_UNEXPECTED_ERROR
    return


def run_publisher_test(
        name_executable: str,
        parameters: str,
        produced_code: "list[int]",
        produced_code_index: int,
        publisher_index: int,
        samples_sent: multiprocessing.Queue,
        last_sample_saved: multiprocessing.Queue,
        verbosity: bool,
        timeout: int,
        file: tempfile.TemporaryFile,
        subscribers_finished: "list[multiprocessing.Event]",
        publisher_finished: multiprocessing.Event):

    """ This function runs the publisher test application with
        the specified parameters. Then it saves the
        return code in the variable produced_code.

        name_executable: <<in>> name of the test application to run
                as a Publisher.
        parameters <<in>>: test application parameter list.
        produced_code <<out>>: this variable will be overwritten with
                the obtained ReturnCode.
        produced_code_index <<in>>: index of the produced_code list
                where the ReturnCode is saved.
        publisher_index <<in>>: index of the publisher. For the first
                publisher it is 1, for the second 2, etc.
        samples_sent <<out>>: this variable contains the samples
                the Publisher sends.
        last_sample_saved <<out>>: this variable contains the last sample
                saved on samples_sent.
        verbosity <<in>>: print debug information.
        timeout <<in>>: time pexpect waits until it matches a pattern.
        file <<inout>>: temporal file to save test application output.
        subscribers_finished <<inout>>: list of events from multiprocessing
                that are set when the subscribers are finished.
                Element 1 of the list is for Subscriber 1, etc.
        publisher_finished <<inout>>: object event from multiprocessing
                that is set when the publisher is finished.

        The function runs the test application as a Publisher
        with the parameters defined.
        The Publisher test application follows the next steps:
            * The topic is created.
            * The Data Writer is created.
            * The Data Writer matches with a Data Reader.
            * The Data Writer sends data.

        If the test application passes one step, it prints a specific
        string pattern. This function matches that pattern and and waits
        for the next input string from the test application. If the
        test application stops at some step, it prints an error message.
        When this function matches an error string (or doesn't match
        an expected pattern in the specified timeout),
        the corresponding ReturnCode is saved in
        produced_code[produced_code_index] and the process finishes.
    """

    try:
        # Step 1: run the executable
        log_message(f'Running test application Publisher {publisher_index}',
                verbosity)
        child_pub = pexpect.spawnu(f'{name_executable} {parameters}')
        child_pub.logfile = file

        # Step 2: Check if the topic is created
        log_message(f'Publisher {publisher_index}: Waiting for topic creation',
                verbosity)
        index = child_pub.expect(
            [
                'Create topic:', # index == 0
                pexpect.TIMEOUT, # index == 1
                pexpect.EOF # index == 2
            ],
            timeout
        )

        if index == 1 or index == 2:
            produced_code[produced_code_index] = ReturnCode.TOPIC_NOT_CREATED
        elif index == 0:
            # Step 3: Check if the writer is created
            log_message(f'Publisher {publisher_index}: Waiting for DataWriter '
                    'creation', verbosity)
            index = child_pub.expect(
                [
                    'Create writer for topic', # index = 0
                    pexpect.TIMEOUT, # index = 1
                    pexpect.EOF # index == 2
                ],
                timeout
            )
            if index == 1 or index == 2:
                produced_code[produced_code_index] = ReturnCode.WRITER_NOT_CREATED
            elif index == 0:
                # Step 4: Check if the writer matches the reader
                log_message(f'Publisher {publisher_index}: Waiting for matching '
                        'DataReader', verbosity)
                index = child_pub.expect(
                    [
                        'on_publication_matched()', # index = 0
                        'on_offered_incompatible_qos', # index = 1
                        'on_inconsistent_topic', # index = 2
                        pexpect.TIMEOUT, # index = 3
                        pexpect.EOF # index == 4
                    ],
                    timeout
                )
                if index == 3 or index == 4:
                    produced_code[produced_code_index] = ReturnCode.READER_NOT_MATCHED
                elif index == 1:
                    produced_code[produced_code_index] = ReturnCode.INCOMPATIBLE_QOS
                elif index == 2:
                    produced_code[produced_code_index] = ReturnCode.INCONSISTENT_TOPIC
                elif index == 0:
                    # In the case that the option -w is selected, the Publisher
                    # saves the samples sent in order, so the Subscriber can check
                    # them. In this way, the script can check some functionality
                    # such as reliability.
                    # In the case that the option -w is not selected, the Publisher
                    # will only save the ReturnCode OK.
                    if '-w' in parameters:
                        # Step 5: Check whether the writer sends the samples
                        index = child_pub.expect([
                                r'\[[0-9]+\]', # index = 0
                                'on_offered_deadline_missed()', # index = 1
                                pexpect.TIMEOUT, # index = 2
                                pexpect.EOF, # index = 3
                            ],
                            timeout)
                        if index == 1 or index == 3:
                            produced_code[produced_code_index] = ReturnCode.DEADLINE_MISSED
                        elif index == 2:
                            produced_code[produced_code_index] = ReturnCode.DATA_NOT_SENT
                        elif index == 0:
                            produced_code[produced_code_index] = ReturnCode.OK
                            log_message(f'Publisher {publisher_index}: Sending '
                                    'samples', verbosity)
                            last_sample = ''
                            for x in range(0, MAX_SAMPLES_SAVED, 1):
                                # At this point, at least one sample has been printed
                                # Therefore, that sample is added to samples_sent.
                                pub_string = re.search(r'[0-9]+ [0-9]+ \[[0-9]+\]',
                                        child_pub.before + child_pub.after)
                                last_sample = pub_string.group(0)
                                samples_sent.put(last_sample)
                                index = child_pub.expect([
                                        r'\[[0-9]+\]', # index = 0
                                        'on_offered_deadline_missed()', # index = 1
                                        pexpect.TIMEOUT, # index = 2
                                        pexpect.EOF, # index = 3
                                    ],
                                    timeout)
                                if index == 1:
                                    produced_code[produced_code_index] = ReturnCode.DEADLINE_MISSED
                                    break
                                elif index == 2 or index == 3:
                                    produced_code[produced_code_index] = ReturnCode.DATA_NOT_SENT
                                    break
                            last_sample_saved.put(last_sample)
                    else:
                        produced_code[produced_code_index] = ReturnCode.OK

        log_message(f'Publisher {publisher_index}: Waiting for Subscribers to finish',
                verbosity)
        for element in subscribers_finished:
            element.wait() # wait for all subscribers to finish
        publisher_finished.set()   # set publisher as finished
        # Send SIGINT to nicely close the application
        child_pub.sendintr()
    except OSError as e:
        produced_code[produced_code_index] = ReturnCode.WRITER_UNEXPECTED_ERROR
    return

def build_unsupported_test_case(
        test_id: str,
        test_case_parameters: dict,
        is_pub_unsupported: bool,
        is_sub_unsupported: bool,
        parameters: "list[str]") -> junitparser.TestCase:
    """ Build a junitparser.TestCase for a test that is not supported by one
        or both sides, without running the actual test application.

        The failure message contains an HTML table with the expected code and
        the produced code (PUB_UNSUPPORTED_FEATURE / SUB_UNSUPPORTED_FEATURE)
        for each entity, mirroring the
        format used by run_test() when a test fails.

        test_id <<in>>: full test identifier (<dict_name>_<test_case_name>).
        test_case_parameters <<in>>: the test parameters dict from the test suite.
        is_pub_unsupported <<in>>: True when the Publisher side is unsupported.
        is_sub_unsupported <<in>>: True when the Subscriber side is unsupported.
        parameters <<in>>: list of fully-built test application parameters.

        Returns a junitparser.TestCase with a Failure result.
    """
    expected_codes = test_case_parameters['expected_codes']

    # build entity labels (Publisher_N / Subscriber_N)
    entity_labels = []
    pub_idx = sub_idx = 0
    for param in parameters:
        if '-P ' in param or param.endswith('-P'):
            pub_idx += 1
            entity_labels.append(f'Publisher_{pub_idx}')
        else:
            sub_idx += 1
            entity_labels.append(f'Subscriber_{sub_idx}')

    unsupported_labels = []
    if is_pub_unsupported:
        unsupported_labels.append('PUB_UNSUPPORTED_FEATURE')
    if is_sub_unsupported:
        unsupported_labels.append('SUB_UNSUPPORTED_FEATURE')

    message = \
        '<table> ' \
            '<tr> ' \
                '<th/> ' \
                '<th> Expected Code </th> ' \
                '<th> Code Produced </th> ' \
            '</tr> '
    for i, label in enumerate(entity_labels):
        is_entity_pub = 'Publisher' in label
        if is_entity_pub and is_pub_unsupported:
            produced = 'PUB_UNSUPPORTED_FEATURE'
        elif not is_entity_pub and is_sub_unsupported:
            produced = 'SUB_UNSUPPORTED_FEATURE'
        else:
            produced = expected_codes[i].name
        message += \
            '<tr> ' \
                f'<th> {label} </th> ' \
                f'<th> {expected_codes[i].name} </th> ' \
                f'<th> {produced} </th> ' \
            '</tr>'
    message += '</table>'
    for i, label in enumerate(entity_labels):
        is_entity_pub = 'Publisher' in label
        if is_entity_pub and is_pub_unsupported:
            info_text = 'This test is not supported by the Publisher.'
        elif not is_entity_pub and is_sub_unsupported:
            info_text = 'This test is not supported by the Subscriber.'
        else:
            info_text = ('This test has not run because the '
                         + ('Publisher' if not is_entity_pub else 'Subscriber')
                         + ' does not support this use case.')
        message += (f'<br><strong> Information {label} </strong>'
                    f'<br> {info_text} <br>')

    case = junitparser.TestCase(test_id)
    case.result = [junitparser.Failure(message)]

    # create an attribute for each entity that will contain their parameters
    for i in range(0, len(parameters)):
        junitparser.TestCase.i = junitparser.Attr(entity_labels[i])
        case.i = parameters[i]

    for i, label in enumerate(entity_labels):
        is_entity_pub = 'Publisher' in label
        if is_entity_pub and is_pub_unsupported:
            code_found = 'PUB_UNSUPPORTED_FEATURE'
        elif not is_entity_pub and is_sub_unsupported:
            code_found = 'SUB_UNSUPPORTED_FEATURE'
        else:
            code_found = 'TEST_NOT_RUN'
        print(f'{label} expected code: {expected_codes[i].name}; '
              f'Code found: {code_found}')

    return case


def run_test(
    name_executable_pub:str,
    name_executable_sub:str,
    test_case: junitparser.TestCase,
    parameters: "list[str]",
    expected_codes: "list[str]",
    verbosity: bool,
    timeout: int,
    check_function: "function"):

    """ Run the Publisher and the Subscriber applications and check
        the actual and the expected ReturnCode.

        name_executable_pub <<in>>: name of the test application to run
                as a Publisher.
        name_executable_sub <<in>>: name of the test application to run
                as a Subscriber.
        test_case <<inout>>: testCase object to test.
        parameters <<in>>: list of test application parameters.
        expected_codes <<in>>: list of ReturnCodes the Publishers and
                the Subscribers would obtain in a non error situation.
        verbosity <<in>>: print debug information.
        timeout <<in>>: time pexpect waits until it matches a pattern.
        check_function <<in>>: function to check how the samples are received
                by the Subscriber. By default it does not check anything.

        The function runs several different processes: one for each Publisher
        and one for each Subscriber test application.
        The number of processes depends on how many elements are in
        the list of parameters.
        Then it checks that the codes obtained are the expected ones.
    """

    log_message(f'run_test parameters:\n'
            f'    name_executable_pub: {name_executable_pub}\n'
            f'    name_executable_sub: {name_executable_sub}\n'
            f'    test_case: {test_case.name}\n'
            f'    parameters: {parameters}\n'
            f'    expected_codes: {expected_codes}\n'
            f'    verbosity: {verbosity}\n'
            f'    timeout: {timeout}\n'
            f'    check_function: {check_function.__name__}',
            verbosity)

    # numbers of publishers/subscriber we will have. It depends on how
    # many strings of parameters we have.
    num_entities = len(parameters)

    # Manager is a shared memory section where all processes can access.
    # 'return_codes' is a list of elements where the different processes
    # (publishers and subscribers test applications) copy their ReturnCode.
    # These ReturnCodes are identified by the index within the list,
    # every index identifies one test application. Therefore, only one
    # test application must modify one element of the list.
    # Once all processes are finished, the list 'return_codes' contains
    # the ReturnCode in the corresponding index. This index is set manually
    # and we need it in order to use it later.
    # Example: (1 Publisher and 1 Subscriber)
    #   Processes:
    #     - Publisher Process (index = 0)
    #     - Subscriber Process (index = 1)
    #   Code contains:
    #     - return_codes[0] contains Publisher test application ReturnCode
    #     - return_codes[1] contains Subscriber test application ReturnCode
    manager = multiprocessing.Manager()
    return_codes = manager.list(range(num_entities))
    samples_sent = [] # used for storing the samples the Publishers send.
                      # It is a list with one Queue for each Publisher.
    last_sample_saved = [] # used for storing the last value sent by each Publisher.

    # list of multiprocessing Events used as semaphores to control the end of
    # the processes, one for each entity.
    subscribers_finished = []
    publishers_finished = []
    publisher_number = 0
    subscriber_number = 0
    # entity_type defines the name of the entity: Publisher/Subscriber_<number>.
    entity_type = []
    # list of files to save the test output, one for each entity.
    temporary_file = []
    # list of test application outputs, one for each entity.
    test_application_output = []
    # list of processes, one for each entity
    entity_process = []
    # list of test application outputs, edited to use in the html code.
    test_application_output_edited = []
    # Create these elements earlier because they are needed
    # to define the processes.
    for element in parameters:
        temporary_file.append(tempfile.TemporaryFile(mode='w+t'))
        if ('-P ' in element or element.endswith('-P')):
            publishers_finished.append(multiprocessing.Event())
            samples_sent.append(multiprocessing.Queue())
            last_sample_saved.append(multiprocessing.Queue())
        elif ('-S ' in element or element.endswith('-S')):
            subscribers_finished.append(multiprocessing.Event())
        else:
            raise RuntimeError('Error in the definition of test '
                'application parameters. Neither Publisher or Subscriber '
                'defined.')

    # Create and run the processes for the different test applications
    for i in range(0, num_entities):
        if ('-P ' in parameters[i] or parameters[i].endswith('-P')):
            entity_process.append(multiprocessing.Process(
                    target=run_publisher_test,
                    kwargs={
                        'name_executable':name_executable_pub,
                        'parameters':parameters[i],
                        'produced_code':return_codes,
                        'produced_code_index':i,
                        'publisher_index':publisher_number+1,
                        'samples_sent':samples_sent[publisher_number],
                        'last_sample_saved':last_sample_saved[publisher_number],
                        'verbosity':verbosity,
                        'timeout':timeout,
                        'file':temporary_file[i],
                        'subscribers_finished':subscribers_finished,
                        'publisher_finished':publishers_finished[publisher_number]}))
            publisher_number += 1
            entity_type.append(f'Publisher_{publisher_number}')
            time.sleep(1)

        elif('-S ' in parameters[i] or parameters[i].endswith('-S')):
            # Wait 1 second before running the subscriber to avoid conflicts between
            # the programs on startup
            time.sleep(1)

            entity_process.append(multiprocessing.Process(
                    target=run_subscriber_test,
                    kwargs={
                        'name_executable':name_executable_sub,
                        'parameters':parameters[i],
                        'produced_code':return_codes,
                        'produced_code_index':i,
                        'subscriber_index':subscriber_number+1,
                        'samples_sent':samples_sent,
                        'last_sample_saved':last_sample_saved,
                        'verbosity':verbosity,
                        'timeout':timeout,
                        'file':temporary_file[i],
                        'subscriber_finished':subscribers_finished[subscriber_number],
                        'publishers_finished':publishers_finished,
                        'check_function':check_function}))
            subscriber_number += 1
            entity_type.append(f'Subscriber_{subscriber_number}')
        else:
            raise RuntimeError('Error in the definition of test '
                'application parameters. Neither Publisher or Subscriber '
                'defined.')

        entity_process[i].start()

    for element in entity_process:
        element.join()     # Wait until the processes finish

    log_message('Reading test application console output from '
                'temporary files',
                verbosity)
    for element in temporary_file:
        element.seek(0)
        test_application_output.append(element.read())

    # create an attribute for each entity that will contain their parameters
    for i in range(0, num_entities):
        junitparser.TestCase.i = junitparser.Attr(entity_type[i])
        test_case.i = parameters[i]

    # code[i] contains publisher/subscriber i test application ReturnCode,
    # If we have 1 Publisher (index 0) and 1 Subscriber (index 1):
    # code[0] will contain entity 0 ReturnCode -> Publisher Return Code
    # code[1] will contain entity 1 ReturnCode -> Subscriber Return Code
    # The order of the entities will depend on the definition of the parameters.
    test_result_correct = True
    for i in range(0, num_entities):
        if expected_codes[i] != return_codes[i]:
            # if any of the ReturnCode does not match with the expected code,
            # there is an error.
            test_result_correct = False

    if test_result_correct:
        print(f'{test_case.name} : OK')

    else:
        print(f'{test_case.name} : ERROR')
        for i in range(0, num_entities):
            print(f'{entity_type[i]} expected code: {expected_codes[i].name}; '
                f'Code found: {return_codes[i].name}')

            log_message(f'\nInformation about {entity_type[i]}:\n '
                      f'{test_application_output[i]} ', verbosity)

            # Change the '\n' and SIGINT chars to html <br>
            test_application_output_edited.append(
                        test_application_output[i]
                        .replace('\n', '<br>')
                        .replace(chr(3),'<br>'))

        # generate the table for the html code.
        message = \
            '<table> ' \
                '<tr> ' \
                    '<th/> ' \
                    '<th> Expected Code </th> ' \
                    '<th> Code Produced </th> ' \
                '</tr> '
        for i in range(num_entities):
            message += \
                '<tr> ' \
                    f'<th> {entity_type[i]} </th> ' \
                    f'<th> {expected_codes[i].name} </th> ' \
                    f'<th> {return_codes[i].name} </th> ' \
                '</tr>'
        message += '</table>'
        for i in range(0, num_entities):
            message += f'<strong> Information {entity_type[i]} </strong>' \
                    f'<br> {test_application_output_edited[i]} <br>'
        message = remove_ansi_colors(message)
        test_case.result = [junitparser.Failure(message)]

    for element in temporary_file:
        element.close()


def add_type_id_results_to_suite(
        suite: junitparser.TestSuite,
        publisher_type_ids: "list[dict]",
        subscriber_type_ids: "list[dict]"):
    """ Compare publisher and subscriber TypeIdentifiers and add one
        TestCase per unique (name, kind) pair to the suite.

        A TestCase passes when both sides report the same value.
        A TestCase fails when the values differ or one side is missing.

        suite <<inout>>: JUnit TestSuite to add the TestCases to.
        publisher_type_ids <<in>>: list of dicts returned by get_type_ids
                for the publisher executable.
        subscriber_type_ids <<in>>: list of dicts returned by get_type_ids
                for the subscriber executable.
    """
    pub_map = {(e['name'], e['kind']): e['value'] for e in publisher_type_ids}
    sub_map = {(e['name'], e['kind']): e['value'] for e in subscriber_type_ids}

    all_keys = sorted(set(pub_map) | set(sub_map))

    for name, kind in all_keys:
        case = junitparser.TestCase(f'typeid {name} [{kind}]')
        pub_val = pub_map.get((name, kind), 'missing')
        sub_val = sub_map.get((name, kind), 'missing')

        pub_display = 'PUB_UNSUPPORTED_FEATURE' if 'not found' in pub_val else pub_val
        sub_display = 'SUB_UNSUPPORTED_FEATURE' if 'not found' in sub_val else sub_val

        message = \
            '<table> ' \
                '<tr> ' \
                    '<th/> ' \
                    '<th> Publisher TypeId </th> ' \
                    '<th> Subscriber TypeId </th> ' \
                '</tr> ' \
                '<tr> ' \
                    f'<th> {kind} </th> ' \
                    f'<th> {pub_display} </th> ' \
                    f'<th> {sub_display} </th> ' \
                '</tr> ' \
            '</table>'

        if pub_val == sub_val and pub_val != 'not found':
            case.system_out = message
            print(f'{case.name} : OK')
        else:
            case.result = [junitparser.Failure(message)]
            if pub_display == 'PUB_UNSUPPORTED_FEATURE' and sub_display == 'SUB_UNSUPPORTED_FEATURE':
                print(f'{case.name} : PUB/SUB UNSUPPORTED')
            elif pub_display == 'PUB_UNSUPPORTED_FEATURE':
                print(f'{case.name} : PUB UNSUPPORTED')
            elif sub_display == 'SUB_UNSUPPORTED_FEATURE':
                print(f'{case.name} : SUB UNSUPPORTED')
            else:
                print(f'{case.name} : NOT_EQUAL')

        suite.add_testcase(case)


class Arguments:
    def parser():
        parser = argparse.ArgumentParser(
            description='Validation of interoperability of products compliant '
                'with OMG DDS-XTYPES standard. This script generates '
                'automatically the verification between two test executables. '
                'It also generates an XML report in JUnit format.',
            add_help=True)

        gen_opts = parser.add_argument_group(title='general options')
        gen_opts.add_argument('--pub-exe',
            default=None,
            required=True,
            type=str,
            metavar='publisher_executable_name',
            help='Path to the Publisher test application. '
                'It may be absolute or relative path. Example: if the executable '
                'is in the same folder as the script: '
                '"-P ./rti_connext_dds-6.1.1_shape_main_linux".')
        gen_opts.add_argument('--sub-exe',
            default=None,
            required=True,
            type=str,
            metavar='subscriber_executable_name',
            help='Path to the Subscriber test application. '
                'It may be absolute or relative path. Example: if the executable '
                'is in the same folder as the script: '
                '"-S ./rti_connext_dds-6.1.1_shape_main_linux".')

        optional = parser.add_argument_group(title='optional parameters')
        optional.add_argument('-v','--verbose',
            default=False,
            required=False,
            action='store_true',
            help='Print debug information to stdout. This option also shows the '
                'test application output in case of error. '
                'If this option is not used, only the test results are printed '
                'in the stdout. (Default: False).')
        optional.add_argument('-x','--data-representation',
            default="2",
            required=False,
            type=str,
            choices=["1","2"],
            help='Data Representation used if no provided when running the '
                'test application. If this application already sets the '
                'data representation, this parameter is not used.'
                'The potential values are 1 for XCDR1 and 2 for XCDR2.'
                'Default value 2.')
        optional.add_argument('--type-object-version',
            default="2",
            required=False,
            type=str,
            choices=["1","2"],
            help='Type Object version used if not provided when running the '
                'test application. If this application already sets the '
                'type object version, this parameter is not used.'
                'If this parameter is not set, it does not add anything to the '
                'application. The potential values are 1 for TypeObject V1 and '
                '2 for TypeObject V2.')
        optional.add_argument('-a', '--periodic-announcement',
            default=0,
            required=False,
            type=int,
            metavar='periodic_announcement_ms',
            help='Indicates the periodic participant announcement period in '
                'ms. Default: 0 (off).')

        tests = parser.add_argument_group(title='Test Case and Test Suite')
        tests.add_argument('-s', '--suite',
            default='test_suite',
            required=False,
            metavar='test_suite_dictionary_file',
            type=str,
            help='Test Suite that is going to be tested. '
                'Test Suite is a file with a Python dictionary defined. It must '
                'be located on the same directory as interoperability_report. '
                'This value should not contain the extension ".py", '
                'only the name of the file. '
                'It will run all the dictionaries defined in the file. '
                '(Default: test_suite).')

        enable_disable = tests.add_mutually_exclusive_group(required=False)
        enable_disable.add_argument('-t', '--test',
            nargs='+',
            default=None,
            required=False,
            type=str,
            metavar='test_cases',
            help='Test Case that the script will run. '
                'This option is not supported with --disable-test. '
                'This allows to set multiple values separated by a space. '
                '(Default: run all Test Cases from the Test Suite.)')
        enable_disable.add_argument('-d', '--disable-test',
            nargs='+',
            default=None,
            required=False,
            type=str,
            metavar='test_cases_disabled',
            help='Test Case that the script will skip. '
                'This allows to set multiple values separated by a space. '
                'This option is not supported with --test. (Default: None)')

        out_opts = parser.add_argument_group(title='output options')
        out_opts.add_argument('--enable-typeid-tests',
            default=False,
            required=False,
            action='store_true',
            help='Run the TypeIdentifier comparison tests and add '
                'them to the report. (Default: False).')
        out_opts.add_argument('-o', '--output-name',
            required=False,
            metavar='filename',
            type=str,
            help='Name of the xml report that will be generated. '
                'If the file passed already exists, it will add '
                'the new results to it. In other case it will create '
                'a new file. '
                '(Default: <publisher_name>-<subscriber_name>-date.xml)')

        return parser

def load_not_supported_manifest(filepath: str) -> set:
    """ Load a not-supported manifest file and return a set of test IDs.

        Each line in the file contains one full test ID
        (format: <dict_name>_<test_case_name>).
        Blank lines and lines starting with '#' are ignored.

        filepath <<in>>: path to the manifest file, or None.

        Returns a (possibly empty) set of test ID strings.
    """
    if filepath is None or not exists(filepath):
        return set()
    not_supported = set()
    with open(filepath) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith('#'):
                not_supported.add(line)
    return not_supported


# this function checks if the test case exist in the test suite
def are_tests_in_test_suite(test_suite, suite_name, test_cases, verbosity):
    all_test_cases_exist = True
    if test_cases != None:
        for i in test_cases:
            if i not in test_suite:
                log_message(f'Test Case <{i}> not contained in Test Suite '
                        f'<{suite_name}>.',
                    verbosity)
                all_test_cases_exist = False
    return all_test_cases_exist

def main():
    parser = Arguments.parser()
    args = parser.parse_args()

    options = {
        'publisher': args.pub_exe,
        'subscriber': args.sub_exe,
        'verbosity': args.verbose,
        'test_suite': args.suite,
        'test_cases': args.test,
        'test_cases_disabled': args.disable_test,
        'data_representation': args.data_representation,
        'type_object_version': args.type_object_version,
        'enable_typeid_tests': args.enable_typeid_tests,
        'periodic_announcement_ms': args.periodic_announcement,
    }

    # The executables's names are supposed to follow the pattern:
    # name_[shape,test]_main
    # We will keep only the part of the name that is useful, deleting the path
    # and the substring '_shape_main' or '_test_main'.
    # Example: if the shape_main application's name (including the path) is:
    #  ./srcCxx/objs/x64Linux4gcc7.3.0/rti_connext_dds-6.1.1_shape_main_linux
    # we will take the substring rti_connext_dds-6.1.1.
    # That will be the name that will appear in the report.
    name_publisher = options['publisher'].split('_shape')[0].split('-shape')[0] \
            .split('_test')[0].split('-test')[0].split('/')[-1]
    name_subscriber = options['subscriber'].split('_shape')[0].split('-shape')[0] \
            .split('_test')[0].split('-test')[0].split('/')[-1]

    if args.output_name is None:
        now = datetime.now()
        date_time = now.strftime('%Y%m%d-%H_%M_%S')
        options['filename_report'] = \
            f'{name_publisher}-{name_subscriber}-{date_time}.xml'
        xml = junitparser.JUnitXml()

    else:
        options['filename_report'] = args.output_name
        file_exists = exists(options['filename_report'])
        if file_exists:
            xml = junitparser.JUnitXml.fromfile(options['filename_report'])
        else:
            xml = junitparser.JUnitXml()

    # TestSuite is a class from junitparser that will contain the
    # results of running different TestCases between two test
    # applications. A TestSuite contains a collection of TestCases.
    suite = junitparser.TestSuite(f"{name_publisher}---{name_subscriber}")

    timeout = 10
    now = datetime.now()

    _manifest_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'unsupported_test_manifest')
    pub_not_supported = load_not_supported_manifest(
        os.path.join(_manifest_dir, f'{name_publisher}.txt'))
    sub_not_supported = load_not_supported_manifest(
        os.path.join(_manifest_dir, f'{name_subscriber}.txt'))

    t_suite_module = importlib.import_module(options['test_suite'])

    if options['enable_typeid_tests']:
        publisher_type_ids = print_ids.get_type_ids(
                exe=options['publisher'],
                test_suite=options['test_suite'],
                type_object_version=options['type_object_version'])

        subscriber_type_ids = print_ids.get_type_ids(
                exe=options['subscriber'],
                test_suite=options['test_suite'],
                type_object_version=options['type_object_version'])

        add_type_id_results_to_suite(suite, publisher_type_ids, subscriber_type_ids)

    else:
        # check that the test_cases selected or disabled are in the test_suite
        # and exit the application if they are not.
        test_cases_in_test_suite = False
        disabled_cases_in_test_suite = False
        for test_suite_name, t_suite_dict in inspect.getmembers(t_suite_module):
            if type(t_suite_dict) is dict and test_suite_name != '__builtins__':
                if type(t_suite_dict) is dict and test_suite_name != '__builtins__':
                    # check that the test_cases selected are in the test_suite
                    # and exit the application if they are not.
                    if are_tests_in_test_suite(
                            t_suite_dict,
                            test_suite_name,
                            options['test_cases'],
                            options['verbosity']):
                        test_cases_in_test_suite = True
                    if are_tests_in_test_suite(
                            t_suite_dict,
                            test_suite_name,
                            options['test_cases_disabled'],
                            options['verbosity']):
                        disabled_cases_in_test_suite = True
        if not test_cases_in_test_suite:
            raise RuntimeError('Test cases to proceed not found in test suite.')
        if not disabled_cases_in_test_suite:
            raise RuntimeError('Disabled test cases not found in test suite.')

        for test_suite_name, t_suite_dict in inspect.getmembers(t_suite_module):
            # getmembers returns all the members in the t_suite_module.
            # Then, 'type(t_suite) is dict' takes all the members that
            # are a dictionary. The only one that is not needed (it is not
            # a test_suite) is __builtins__, and it is skipped.
            if type(t_suite_dict) is dict and test_suite_name != '__builtins__':
                for test_case_name, test_case_parameters in t_suite_dict.items():
                    # TestCase is a class from junitparser whose attributes
                    # are: name and result (OK, Failure, Error or Skipped).

                    if options['test_cases_disabled'] is not None \
                            and test_case_name in options['test_cases_disabled']:
                        # if there are test cases disabled and the script is
                        # processing one of them, continue
                        print(f'Test Case {test_case_name} disabled.')
                        continue

                    elif options['test_cases'] is not None \
                            and test_case_name not in options['test_cases']:
                        # if only specific test cases are enabled and the script
                        # is not processing one of them, continue
                        continue
                    else:
                        # if the test case is processed

                        parameters = test_case_parameters['apps']
                        if 'common_args' in test_case_parameters:
                            common_args = test_case_parameters['common_args']
                            # Add the common_args to all elements in parameters
                            parameters = [s + f' {common_args[0]}' for s in parameters]

                        # check parameters start with pub-exe or sub-exe and they
                        # are creating publisher/subscriber apps accordingly
                        parameters = check_pub_sub_app_params(parameters)

                        for i, element in enumerate(parameters):
                            if not '-x ' in element and options['data_representation'] is not None:
                                parameters[i] += f' -x {options["data_representation"]}'
                            if not '--type-object-version ' in element and options['type_object_version'] is not None:
                                parameters[i] += f' --type-object-version {options["type_object_version"]}'
                            if options['periodic_announcement_ms'] > 0 \
                                    and 'connext' in options['publisher'].lower() \
                                    and '-P' in element.split() \
                                    and not '--periodic-announcement ' in element:
                                parameters[i] += f' --periodic-announcement {options["periodic_announcement_ms"]}'

                        # check if the test is supported or not before running it
                        test_id = f'{test_suite_name}_{test_case_name}'
                        is_pub_unsupported = test_id in pub_not_supported
                        is_sub_unsupported = test_id in sub_not_supported
                        if is_pub_unsupported or is_sub_unsupported:
                            print(f'{test_id} : UNSUPPORTED')
                            case = build_unsupported_test_case(
                                test_id, test_case_parameters,
                                is_pub_unsupported, is_sub_unsupported,
                                parameters)
                            suite.add_testcase(case)
                            continue

                        expected_codes = test_case_parameters['expected_codes']
                        if ('check_function' in test_case_parameters):
                            if callable(test_case_parameters['check_function']):
                                check_function = test_case_parameters['check_function']
                            else:
                                raise RuntimeError('Cannot process function of '
                                    f'test case: {test_case_name}')
                        else:
                            check_function = no_check

                        assert(len(parameters) == len(expected_codes))

                        case = junitparser.TestCase(f'{test_suite_name}_{test_case_name}')
                        now_test_case = datetime.now()
                        log_message(f'Running test: {test_case_name}', options['verbosity'])
                        run_test(name_executable_pub=options['publisher'],
                                name_executable_sub=options['subscriber'],
                                test_case=case,
                                parameters=parameters,
                                expected_codes=expected_codes,
                                verbosity=options['verbosity'],
                                timeout=timeout,
                                check_function=check_function)
                        case.time = (datetime.now() - now_test_case).total_seconds()
                        suite.add_testcase(case)

    suite.time = (datetime.now() - now).total_seconds()
    xml.add_testsuite(suite)

    xml.write(options['filename_report'])

if __name__ == '__main__':
    main()
